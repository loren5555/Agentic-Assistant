"""Collect daily leads with bounded scholarly searches and one public web pass."""

from collections import Counter
from datetime import date, timedelta
from math import ceil
import shlex

from assistant.components.recommendations.collector.models import CollectionRequest, CollectionResult, SearchDirection
from assistant.components.recommendations.collector.policy import age_bounds, age_bucket
from assistant.components.recommendations.discovery.models import DiscoveryResult
from logger import get_logger, trace_call
from plugins.recommendations.collector.common import (
    active_queries, attributed_candidate, fill_reports, interest_queries,
    merge_candidates, new_reports, public_query,
)
from plugins.recommendations.sources.aminer import recommend
from plugins.recommendations.sources.arxiv import ArxivSource

WEB_COLUMNS = ("Understanding Daily", "Exceptional Event")


def search_directions(request: CollectionRequest, max_keywords: int = 5) -> list[SearchDirection]:
    """Prioritize reusable searches by coverage deficit and available stock."""
    positive = interest_queries(request, max_keywords)
    if not positive:
        return []
    stock = Counter((c.breadth, age_bucket(c.published_date, request.day)) for c in request.pool)
    cells = sorted(
        request.coverage,
        key=lambda cell: cell.deficit - max(cell.available, stock[(cell.breadth, cell.age)]),
        reverse=True,
    )
    reusable = [(direction, query) for direction in request.directions
                if (query := public_query(direction.query, max_keywords))]
    planned = []
    for position, cell in enumerate(cells):
        if cell.target <= 0:
            continue
        saved = [(direction, query) for direction, query in reusable if direction.breadth == cell.breadth]
        exact = [(direction, query) for direction, query in saved if direction.age == cell.age]
        if exact or saved:
            matches = exact or saved
            _, query = matches[position % len(matches)]
        else:
            topic = positive[position % len(positive)]
            suffix = {
                "Core": "", "Broader": " deep learning", "Neighboring": " control game theory",
                "Cross-disciplinary": " mathematical foundations",
            }[cell.breadth]
            query = public_query(topic + suffix, max_keywords)
        if query:
            planned.append(SearchDirection(
                query=query, breadth=cell.breadth, age=cell.age, reason="Coverage-driven research search",
            ))
    unique = {(d.query, d.breadth, d.age): d for d in planned}
    return list(unique.values())[:request.max_queries]


def refill_directions(directions: list[SearchDirection], purpose: str, max_keywords: int) -> list[SearchDirection]:
    """Try a different bounded search when first-pass evidence did not qualify."""
    if not directions:
        return []
    first = directions[0]
    terms = shlex.split(first.query)
    if len(terms) > 1:
        query = shlex.join(terms[:-1])
    else:
        words = terms[0].split()
        if len(words) > 1:
            query = shlex.join([" ".join(words[:-1])])
        else:
            query = shlex.join([words[0], purpose] if max_keywords > 1 else [f"{words[0]} {purpose}"])
    alternate = first.model_copy(update={"query": query, "reason": "Alternate query after an edition coverage gap"})
    return [alternate, *(direction for direction in directions if direction.query != query)]


class Collector:
    """Run one daily acquisition under the shared query and candidate budgets."""

    def __init__(self, options, source_options, *, aminer_api_key="", web_collector=None, web_error="") -> None:
        self.aminer_api_key = aminer_api_key
        self.source = ArxivSource(source_options)
        self.web_collector = web_collector
        self.web_error = web_error
        self.logger = get_logger("plugins.recommendations.collector.local")

    @trace_call("component", "collector.collect")
    async def collect(self, request: CollectionRequest) -> CollectionResult:
        """Give each requested column a search opportunity before adding more queries."""
        reports = new_reports(request)
        keywords = self.source.settings.max_keywords
        active = active_queries(request, keywords)
        interests = interest_queries(request, keywords)
        frontier = [SearchDirection(query=query, breadth="Core", age="quarter", reason="Recent research search")
                    for query in (interests or active)]
        mainline = [SearchDirection(query=query, breadth="Core", age="year", reason="Active research search")
                    for query in active]
        if not mainline and interests:
            mainline = [SearchDirection(query=interests[0], breadth="Core", age="year",
                                        reason="Mainline search from current interests")]
            mainline.extend(direction for direction in search_directions(request, keywords)
                            if (direction.query, direction.age) != (interests[0], "year"))
        if getattr(request, "targeted", False):
            mainline = refill_directions(mainline, "methods", keywords)
            frontier = refill_directions(frontier, "recent advances", keywords)
        column_directions = {"Mainline Deep Read": mainline, "Frontier Radar": frontier}

        scholarly, web, failures = [], [], {}
        for column, report in reports.items():
            if column in WEB_COLUMNS and self.web_collector is None:
                if self.web_error:
                    report.failures.append(self.web_error)
                    failures["collector:codex"] = self.web_error
                else:
                    report.notes.append("Codex web collection is unavailable.")
            elif column in column_directions and not column_directions[column]:
                report.notes.append("No public technical terms available to search.")
            elif len(scholarly) + len(web) >= request.max_queries:
                report.notes.append("Skipped because the collection query budget was exhausted.")
            elif column in WEB_COLUMNS:
                web.append(column)
            else:
                scholarly.append((column, "arXiv", column_directions[column][0]))

        extras = []
        for column, _, direction in scholarly:
            if self.aminer_api_key:
                extras.append((column, "AMiner", direction))
            else:
                reports[column].notes.append("AMiner was unavailable; used arXiv for scholarly discovery.")
        for position in range(1, max(len(mainline), len(frontier))):
            extras.extend((column, "arXiv", column_directions[column][position])
                          for column in ("Frontier Radar", "Mainline Deep Read")
                          if column in reports and position < len(column_directions[column]))
        slots = request.max_queries - len(scholarly) - len(web)
        scholarly.extend(extras[:max(0, slots)])
        for column, channel, _ in extras[max(0, slots):]:
            if channel == "AMiner":
                reports[column].notes.append("Supplemental AMiner search was skipped within the query budget.")

        candidates, notes, executed = [], [], []
        process = None
        self.logger.info("Local collection started: columns=%d scholarly_queries=%d web_columns=%d.",
                         len(reports), len(scholarly), len(web))
        for position, (column, channel, direction) in enumerate(scholarly, 1):
            report = reports[column]
            remaining = request.max_candidates - len(candidates)
            if remaining <= 0:
                report.notes.append("Further searches were skipped after reaching the candidate limit.")
                continue
            limit = ceil(remaining / (len(scholarly) - position + 1 + len(web)))
            terms = self.source.query_terms(direction.query)
            if channel == "arXiv":
                newest_first = column == "Frontier Radar"
                since = None
                if newest_first:
                    until = date.fromisoformat(request.day)
                    since = (until - timedelta(days=getattr(request, "frontier_days", 90) - 1)).isoformat()
                elif active:
                    since = "1991-01-01"
                start, end = (since, request.day) if since else age_bounds(request.day, direction.age)
                bounds = f"{max(start, '1991-01-01')} through {end}"
                date_order = "; newest first" if newest_first else ""
                query = f"arXiv: {shlex.join(terms)} ({bounds}{date_order})"
            else:
                query = f"AMiner: {' '.join(terms)}"
                if column == "Frontier Radar":
                    report.notes.append("AMiner supplies leads; their exact original dates require verification.")
            if channel not in report.channels:
                report.channels.append(channel)
            report.queries.append(query)
            executed.append(direction)
            try:
                if channel == "arXiv":
                    found, limits = await self.source.search(
                        direction, request.day, limit, since=since, newest_first=newest_first,
                    )
                    report.notes.extend(limits)
                    notes.extend(limits)
                else:
                    found = await recommend(direction.model_copy(update={"query": " ".join(terms)}),
                                            limit, api_key=self.aminer_api_key)
            except Exception as error:
                detail = f"{query}: {type(error).__name__}: {error}"
                failures[f"{channel.lower()}:{position}"] = detail
                report.failures.append(detail)
                self.logger.warning("Scholarly search failed (%s): %s.", channel, type(error).__name__)
                continue
            accepted = [prepared.model_copy(update={"column_hints": [column]})
                        for candidate in found[:limit]
                        if (prepared := attributed_candidate(candidate)) is not None]
            if len(accepted) < len(found[:limit]):
                report.notes.append(f"{channel} returned {len(found[:limit]) - len(accepted)} unusable links or records.")
            candidates = merge_candidates([*candidates, *accepted])

        if web:
            remaining = request.max_candidates - len(candidates)
            if remaining > 0:
                web_result = await self.web_collector.collect(request.model_copy(update={
                    "columns": web, "max_queries": len(web), "max_candidates": remaining,
                }))
                discovery = web_result.discovery
                candidates = merge_candidates([*candidates, *discovery.candidates])
                notes.extend(discovery.notes)
                failures.update(web_result.failures)
                reports.update(discovery.column_reports)
                process = discovery.process
            else:
                for column in web:
                    reports[column].notes.append("Skipped because the candidate budget was exhausted.")

        fill_reports(reports, candidates)
        self.logger.info("Local collection completed: candidates=%d source_failures=%d.", len(candidates), len(failures))
        return CollectionResult(
            mode=request.mode, purpose=getattr(request, "purpose", "exploration"),
            directions=executed, failures=failures,
            discovery=DiscoveryResult(
                candidates=candidates, notes=notes, source_failures=failures,
                column_reports=reports, process=process,
            ),
        )
