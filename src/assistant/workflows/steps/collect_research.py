"""Checkpoint acquisition inputs, source work and reusable search directions.

Interests, rolling publication coverage and available Pool stock enter a bounded
Collector request. Deep directions remain available for subsequent light scans.
Source failures stay visible; the editorial workflow may still use existing stock.
"""

import json
from collections import Counter
from threading import Lock

from dbos import DBOS
from assistant.components.recommendations.categories import CATEGORIES
from assistant.components.recommendations.collector.models import (
    CollectionRequest,
    CollectionResult,
    SearchDirection,
)
from assistant.components.recommendations.collector.policy import (
    coverage_table,
    age_bucket,
)
from assistant.components.recommendations.discovery.models import ColumnCollectionReport, DiscoveryResult
from logger import trace_call
from plugins._shared.chatgpt import ChatGPTAuthError


# Light and deep DBOS steps can finish concurrently in the same service.
_history_lock = Lock()


@DBOS.step(name="ResearchWorkflows.collection_brief")
@trace_call("step", "prepare_collection")
def collection_brief(self, day, mode, interests, columns=None):
    """Read stock and coverage before any source query decides what to acquire."""
    self.logger.info(
        "Preparing collection: mode=%s interests=%d.", mode, len(interests)
    )
    policy = self.settings.collector
    entries = self.services.discovery_pool.read_candidates()
    counts = self.index.coverage_counts(day, self.settings.coverage_days)
    cells = coverage_table(
        self.settings.exploration,
        self.settings.ages,
        counts,
        self.settings.minimum_count,
    )
    stock = Counter(
        (entry.candidate.breadth, age_bucket(entry.candidate.published_date, day))
        for entry in entries
    )
    for cell in cells:
        cell.available = stock[(cell.breadth, cell.age)]
    plan_path = self.directory / "collector-directions.json"
    plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
    directions = [SearchDirection.model_validate(item) for item in plan.get("directions", [])]
    requested_columns = list(CATEGORIES) if columns is None else list(dict.fromkeys(columns))
    self.logger.info(
        "Collection brief ready: pool=%d coverage_cells=%d saved_directions=%d.",
        len(entries),
        len(cells),
        len(directions),
    )
    return CollectionRequest(
        day=day,
        mode=mode,
        interests=interests,
        coverage=cells,
        pool=[entry.candidate for entry in entries[: policy.context_pool_size]],
        directions=directions,
        recent_queries=plan.get("recent_queries", []),
        recent_day=plan.get("recent_day", ""),
        recent_counts=plan.get("recent_counts", {}),
        max_queries=policy.query_budget(mode),
        max_candidates=policy.max_candidates,
        columns=requested_columns,
        targeted=columns is not None,
        frontier_days=policy.frontier_days,
    )


@DBOS.step(name="ResearchWorkflows.collect")
@trace_call("step", "collect_research")
async def collect(self, request: CollectionRequest) -> CollectionResult:
    """Checkpoint the whole acquisition, including Codex telemetry and source limits."""
    self.logger.info("Research collection started: mode=%s.", request.mode)
    try:
        result = await self.services.collector(request.mode).collect(request)
    except ChatGPTAuthError:
        raise
    except Exception as error:
        if not getattr(request, "targeted", False):
            raise
        detail = f"Collector refill failed ({type(error).__name__}): {error}"
        self.logger.exception("Targeted collection failed; retaining the current edition candidates.")
        failures = {"collector": detail}
        result = CollectionResult(
            mode=request.mode, purpose=getattr(request, "purpose", "exploration"),
            directions=[], failures=failures,
            discovery=DiscoveryResult(
                candidates=[], notes=[detail], source_failures=failures,
                process=getattr(error, "process", None),
                column_reports={column: ColumnCollectionReport(failures=[detail]) for column in request.columns},
            ),
        )
    self.logger.info(
        "Research collection completed: mode=%s candidates=%d failures=%d.",
        request.mode,
        len(result.discovery.candidates),
        len(result.failures),
    )
    return result


@DBOS.step(name="ResearchWorkflows.pool_catalog")
def pool_catalog(self):
    return self.services.recommendation_tags.catalog()


@DBOS.step(name="ResearchWorkflows.prepare_candidate")
@trace_call("step", "prepare_candidate")
async def prepare_candidate(self, candidate, catalog):
    """Checkpoint one Chinese display entry independently of its siblings."""
    self.logger.info("Preparing Pool candidate: %s.", candidate.title)
    try:
        translated = await self.services.pool_editor.translate_pool([candidate], catalog)
        if len(translated.items) != 1 or translated.items[0].id != candidate.id:
            raise ValueError("Pool translation returned an unexpected candidate identity")
        display = translated.items[0]
        directions, = self.services.recommendation_tags.resolve_batch([display.directions])
        self.logger.info("Prepared Pool candidate: %s.", candidate.title)
        return candidate.model_copy(update={
            "display_title": display.display_title, "summary": display.summary,
            "topics": candidate.topics or display.topics, "direction_ids": directions,
            "discovery_reason": display.discovery_reason,
        }), None
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        # Record an expected item-level failure as a completed outcome. DBOS
        # rewinds from the first failed step when a later Pool write fails.
        reason = type(exc).__name__
        self.logger.warning("Pool preparation failed for %s (%s).", candidate.title, reason)
        return None, reason


async def prepare_pool_display(self, result: CollectionResult) -> CollectionResult:
    pending = result.discovery.candidates
    if not pending:
        return result
    catalog = self.pool_catalog()
    ready = []
    timeouts = unlocalized = 0
    for candidate in pending:
        prepared, error = await self.prepare_candidate(candidate, catalog)
        if prepared is None:
            timeouts += error == "TimeoutError"
            unlocalized += 1
            ready.append(candidate)
            result.discovery.source_failures[f"display:{candidate.id}"] = f"{error}: {candidate.title}"
            reports = getattr(result.discovery, "column_reports", {})
            for column in getattr(candidate, "column_hints", []):
                if column in reports:
                    reports[column].failures.append(f"Pool preparation failed ({error}): {candidate.title}")
        else:
            ready.append(prepared)
    summary = (f"Pool preparation: discovered={len(pending)} translated={len(ready) - unlocalized} "
               f"original_metadata_retained={unlocalized} timed_out={timeouts}.")
    result.discovery.notes.append(summary)
    self.logger.info(summary)
    result.discovery.candidates = ready
    return result


@DBOS.step(name="ResearchWorkflows.save_directions")
@trace_call("step", "save_collection_directions")
def save_directions(self, result: CollectionResult, day: str) -> None:
    """Keep reusable exploration directions across subsequent light refreshes."""
    if getattr(result, "purpose", "exploration") != "exploration":
        return
    refresh_plan = result.mode == "deep" and bool(result.directions)
    reports = getattr(result.discovery, "column_reports", {})
    queries = list(dict.fromkeys(
        query.partition(": ")[2] for report in reports.values()
        for query in report.queries if ": " in query
    ))[:20]
    if not refresh_plan and not queries:
        return
    self.directory.mkdir(parents=True, exist_ok=True)
    path = self.directory / "collector-directions.json"
    with _history_lock:
        plan = json.loads(path.read_text()) if path.exists() else {"directions": []}
        if refresh_plan and day >= plan.get("day", ""):
            plan.update(day=day, directions=[d.model_dump() for d in result.directions])
        if queries and day >= plan.get("recent_day", ""):
            counts = {column: report.found for column, report in reports.items() if report.queries}
            plan.update(recent_day=day, recent_queries=queries, recent_counts=counts)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(plan, ensure_ascii=False, indent=2))
        temporary.replace(path)
    self.logger.info(
        "Exploration history saved: directions=%d recent_queries=%d.",
        len(plan["directions"]), len(plan.get("recent_queries", [])),
    )


@DBOS.step(name="ResearchWorkflows.read_pool")
@trace_call("step", "read_pool")
def read_pool(self):
    """Load current eligible entries for a new edition, including earlier batches."""
    return self.services.discovery_pool.read_candidates()
