"""Find paper leads for watched Ideas and publish the saved daily edition."""

import asyncio
import shlex
import unicodedata
from datetime import datetime
from itertools import chain, zip_longest
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dbos import DBOS

from assistant.components.recommendations.collector.models import SearchDirection
from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.source_policy import is_openreview, primary_candidate
from assistant.components.recommendations.focused import (
    FocusedEdition, FocusedIdea, FocusedIdeaContext, FocusedPaper, MAX_FOCUSED_PAPERS,
)
from assistant.components.recommendations.focused_queries import focused_queries, public_search_group, query_key
from logger import get_logger, trace_call
from plugins._shared.chatgpt import ChatGPTAuthError
from plugins.recommendations.sources.aminer import recommend


CANDIDATES_PER_QUERY = 4
READS_PER_IDEA_PER_SOURCE = 4
logger = get_logger("workflows.tasks.focused_papers")
FOCUSED_SOURCES = ("aminer", "arxiv")


def _is_today(day: str) -> bool:
    return day == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def _web_host(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and not parts.username and not parts.password:
            return parts.hostname or ""
    except ValueError:
        pass
    return ""


def _paper_keys(candidate) -> set[str]:
    title = "".join(char for char in unicodedata.normalize("NFKC", candidate.title).casefold() if char.isalnum())
    keys = {candidate_identity(candidate), candidate_identity(candidate.model_copy(update={"doi": ""}))}
    if title:
        keys.add(f"title:{title}")
    if candidate.id.startswith("aminer:"):
        keys.add(candidate.id)
    return keys


async def finish_focused_papers(self, day: str) -> None:
    """Preserve the normal Feed result if independent focused work fails."""
    providers = self.services.config.providers
    if self.demo or "demo" in {providers.evidence, providers.recommender}:
        return
    try:
        await self.focused_papers(day)
    except Exception as error:
        logger.warning("Could not complete the local focused paper edition: day=%s error=%s.", day, type(error).__name__)
        try:
            self.save_focused_papers(FocusedEdition(day=day, status="unavailable", failures=["workflow"]))
        except Exception as save_error:
            logger.warning("Could not save the focused paper failure state: day=%s error=%s.", day, type(save_error).__name__)
    await self.sync_focused_dashboard(day)
    await self.sync_focused_research_feed()


@DBOS.step(name="ResearchWorkflows.sync_focused_dashboard")
async def sync_focused_dashboard(self, day: str) -> dict | None:
    """Publish committed results, including a previously saved edition on a retry."""
    if not _is_today(day):
        return
    try:
        dashboard = self.services.focused_dashboard
        if dashboard is None:
            return
        edition = self.index.focused_edition(day)
        if edition is not None:
            await asyncio.to_thread(dashboard.publish, edition)
            return {"day": day, "status": "verified"}
    except Exception as error:
        status = getattr(error, "status", None)
        logger.warning("Could not sync the Notion focused edition: day=%s error=%s http_status=%s.",
                       day, type(error).__name__, status if isinstance(status, int) else None)
        return {"day": day, "status": "unverified", "error_type": type(error).__name__,
                "http_status": status if isinstance(status, int) else None}


@DBOS.step(name="ResearchWorkflows.sync_focused_research_feed")
async def sync_focused_research_feed(self) -> dict | None:
    """Archive saved editions independently from their searches and Dashboard updates."""
    try:
        feed = self.services.focused_research_feed
        if feed is None:
            return
        editions = self.index.pending_focused_editions(feed.data_source_id)
    except Exception as error:
        logger.warning("Could not read the pending focused archive: error=%s.", type(error).__name__)
        return {"status": "unverified", "error_type": type(error).__name__}

    failures, first = 0, None
    for edition in editions:
        try:
            await asyncio.to_thread(feed.publish, edition)
            self.index.record_focused_feed_receipt(feed.data_source_id, edition.day)
        except Exception as error:
            failures += 1
            if first is None:
                status = getattr(error, "status", None)
                first = (edition.day, type(error).__name__, status if isinstance(status, int) else None)
    if first is not None:
        logger.warning(
            "Focused Research Feed sync incomplete: pending_editions=%d first_day=%s error=%s http_status=%s.",
            failures, *first,
        )
        return {"status": "unverified", "pending": failures, "error_type": first[1], "http_status": first[2]}
    return {"status": "verified", "archived": len(editions)}


@DBOS.step(name="ResearchWorkflows.should_refresh_focused_papers")
def should_refresh_focused_papers(self, day: str) -> tuple[bool, str | None]:
    # Recovered schedule triggers may belong to a day before the current watches.
    if not _is_today(day):
        return False, "past_day"
    edition = self.index.focused_edition(day)
    return (False, "retained") if edition and edition.papers else (True, None)


@DBOS.step(name="ResearchWorkflows.read_focused_topics")
def read_focused_topics(self, day: str):
    return self.services.focused_ideas.list_topics() if _is_today(day) else []


@DBOS.step(name="ResearchWorkflows.read_focused_ideas")
def read_focused_ideas(self, day: str) -> tuple[list[FocusedIdeaContext], bool]:
    return self.services.focused_ideas.list_watched_ideas() if _is_today(day) else ([], False)


@DBOS.step(name="ResearchWorkflows.plan_focused_queries")
@trace_call("step", "plan_focused_queries")
async def plan_focused_queries(self, day: str, context: FocusedIdeaContext):
    observation = {"idea": context.idea}
    if not _is_today(day):
        return [], False, {**observation, "reason": "past_day"}
    try:
        plan = await self.services.recommender.plan_focused_search(context)
        groups = plan.groups
    except ChatGPTAuthError:
        raise
    except Exception as error:
        logger.warning("Could not plan focused search: %s.", type(error).__name__)
        observation["error_type"] = type(error).__name__
        groups = []
    queries = focused_queries(context, groups)
    return queries, len(queries) < 2, observation


@DBOS.step(name="ResearchWorkflows.search_focused_topic")
@trace_call("step", "search_focused_topic")
async def search_focused_topic(self, public_topic: str, day: str, source: str):
    """Keep the historical single-topic checkpoint."""
    return (await _search_focused(self, public_topic, day, source))[:2]


@DBOS.step(name="ResearchWorkflows.search_focused_group")
@trace_call("step", "search_focused_group")
async def search_focused_group(self, group: tuple[str, ...], day: str, source: str,
                               ideas: tuple[FocusedIdea, ...] = ()):
    """Send only the validated public terms to the selected source."""
    if not group or public_search_group(group) != group:
        return [], "planning", {"source": source, "ideas": ideas, "status": "skipped", "reason": "invalid_query"}
    candidates, failure, observation = await _search_focused(self, " ".join(group), day, source, topics=group)
    return candidates, failure, {"source": source, "ideas": ideas, **observation}


async def _search_focused(self, public_topic, day, source, *, topics=None):
    if not _is_today(day):
        return [], None, {"status": "skipped", "reason": "past_day", "terms": topics}
    direction = SearchDirection(query=public_topic, breadth="Core", age="year")
    terms = topics or (public_topic,)
    try:
        if source == "aminer":
            api_key = self.services.aminer_api_key
            if not api_key:
                return [], None, {"status": "skipped", "reason": "unconfigured", "terms": terms}
            papers = await recommend(direction, CANDIDATES_PER_QUERY, api_key=api_key, topics=topics)
        else:
            terms = topics if topics and len(topics) > 1 else tuple(public_topic.split())
            arxiv_direction = direction.model_copy(update={"query": shlex.join(terms)})
            arxiv = self.services.focused_arxiv
            terms = arxiv.query_terms(arxiv_direction.query)
            papers, _ = await arxiv.search(
                arxiv_direction, day, CANDIDATES_PER_QUERY, since="1991-01-01", log_query=topics is None,
            )
        return papers, None, {"status": "completed", "terms": terms}
    except Exception as exc:
        # Preserve diagnostic codes without recording response bodies or credentials.
        observation = {"status": "failed", "terms": terms, "error_type": type(exc).__name__}
        status = getattr(getattr(exc, "response", None), "status_code", None)
        code = getattr(exc, "platform_code", None)
        if isinstance(status, int):
            observation["http_status"] = status
        if isinstance(code, int):
            observation["platform_code"] = code
        logger.warning("Focused search unavailable: source=%s error=%s http_status=%s platform_code=%s.",
                       source, type(exc).__name__, observation.get("http_status"), observation.get("platform_code"))
        return [], source, observation


@DBOS.step(name="ResearchWorkflows.focused_paper_seen")
def focused_paper_seen(self, keys: set[str]) -> bool:
    return self.index.focused_seen(keys)


@DBOS.step(name="ResearchWorkflows.read_focused_evidence")
@trace_call("step", "read_focused_evidence")
async def read_focused_evidence(self, day: str, candidate):
    if _is_today(day):
        return await self.services.evidence.read(candidate)


@DBOS.step(name="ResearchWorkflows.assess_focused_paper")
@trace_call("step", "assess_focused_paper")
async def assess_focused_paper(self, day: str, question, candidate, evidence):
    if _is_today(day):
        return await self.services.recommender.assess_focused(question, candidate, evidence)


@DBOS.step(name="ResearchWorkflows.assess_focused_idea_paper")
@trace_call("step", "assess_focused_idea_paper")
async def assess_focused_idea_paper(self, day: str, context: FocusedIdeaContext, candidate, evidence):
    if _is_today(day):
        return await self.services.recommender.assess_focused_idea(context, candidate, evidence)


@DBOS.step(name="ResearchWorkflows.save_focused_papers")
def save_focused_papers(self, edition: FocusedEdition, skips=()):
    if _is_today(edition.day):
        saved = self.index.save_focused_edition(edition)
        return {"edition": saved, "skips": skips, "status": "saved" if saved is not None else "retained"}
    return {"edition": None, "skips": skips, "status": "past_day"}


@DBOS.workflow(name="ResearchWorkflows.focused_papers")
@trace_call("workflow", "focused_papers")
async def focused_papers(self, day: str) -> None:
    """Check current watches on each dispatch until a nonempty edition is saved."""
    refresh = self.should_refresh_focused_papers(day)
    # Older runs stored a boolean here and a two-field planning/search result.
    if not (refresh[0] if isinstance(refresh, (tuple, list)) else refresh):
        return
    try:
        ideas, incomplete_ideas = self.read_focused_ideas(day)
    except Exception as exc:
        logger.warning("Could not read focused Idea watches: %s.", type(exc).__name__)
        self.save_focused_papers(FocusedEdition(day=day, status="unavailable", failures=["ideas"]))
        return
    if not ideas:
        self.save_focused_papers(FocusedEdition(
            day=day, status="unavailable" if incomplete_ideas else "no_topics",
            ideas=None if incomplete_ideas else [], failures=["ideas"] if incomplete_ideas else [],
        ))
        return

    plans, failures, papers, seen, served, skips = [], [], [], set(), set(), []
    if incomplete_ideas:
        failures.append("ideas")
    for context in ideas:
        groups, incomplete = (await self.plan_focused_queries(day, context))[:2]
        if incomplete:
            failures.append("planning")
        if groups:
            plans.append((context, groups))
        else:
            skips.extend({"idea": context.idea, "source": source, "reason": "no_queries"}
                         for source in FOCUSED_SOURCES)

    for source in FOCUSED_SOURCES:
        uncovered = [(context, groups) for context, groups in plans if context.idea.url not in served]
        skips.extend({"idea": context.idea, "source": source, "reason": "covered"}
                     for context, _ in plans if context.idea.url in served)
        if len(papers) == MAX_FOCUSED_PAPERS:
            skips.extend({"idea": context.idea, "source": source, "reason": "limit"}
                         for context, _ in uncovered)
        if not uncovered or len(papers) == MAX_FOCUSED_PAPERS:
            break
        batches = await _search_ideas(self, day, source, uncovered, failures)
        reviewed = {context.idea.url: [] for context, _ in uncovered}
        for row in zip_longest(*batches):
            for (context, _), candidate in zip(uncovered, row, strict=True):
                checked = reviewed[context.idea.url]
                if len(checked) == READS_PER_IDEA_PER_SOURCE:
                    continue
                paper = await _read_lead(self, day, context, candidate, source, seen, checked, failures)
                if paper is not None:
                    papers.append(paper)
                    seen.update(paper.keys)
                    served.add(context.idea.url)
                if len(papers) == MAX_FOCUSED_PAPERS:
                    break
            if len(papers) == MAX_FOCUSED_PAPERS:
                break

    status = "ready" if papers else "unavailable" if failures else "no_matches"
    self.save_focused_papers(FocusedEdition(day=day, status=status, papers=papers,
                                           ideas=[context.idea for context in ideas],
                                           failures=list(dict.fromkeys(failures))), skips)


async def _search_ideas(self, day, source, plans, failures):
    ideas_by_query = {}
    for context, groups in plans:
        for group in groups:
            ideas_by_query.setdefault(query_key(group), []).append(context.idea)
    cached, batches = {}, []
    for _, groups in plans:
        per_group = []
        for group in groups:
            key = query_key(group)
            if key not in cached:
                outcome = await self.search_focused_group(group, day, source, tuple(ideas_by_query[key]))
                candidates, failure = outcome[:2]
                cached[key] = candidates
                if failure:
                    failures.append(failure)
            per_group.append(cached[key])
        # A new theme's top result precedes lower-ranked results from earlier themes.
        batches.append(candidate for candidate in chain.from_iterable(zip_longest(*per_group)) if candidate is not None)
    return batches


async def _read_lead(self, day, context, raw_candidate, source, seen, checked, failures):
    if raw_candidate is None or raw_candidate.demo or not _web_host(raw_candidate.url):
        return None
    sources = [source for source in raw_candidate.quality.sources if _web_host(source)]
    quality = raw_candidate.quality.model_copy(update={"sources": sources})
    candidate = primary_candidate(raw_candidate.model_copy(update={"quality": quality, "discovery_reason": ""}))
    if candidate is None or not _web_host(candidate.url):
        return None
    keys = _paper_keys(candidate)
    if keys & seen or any(keys & previous for previous in checked) or self.focused_paper_seen(keys):
        return None
    checked.append(keys)
    try:
        evidence = await self.read_focused_evidence(day, candidate)
        if evidence is None:
            return None
        host = _web_host(evidence.source_url)
        if (not evidence.primary_source or not evidence.text.strip() or not host or is_openreview(evidence.source_url)
                or host == "aminer.cn" or host.endswith(".aminer.cn")):
            failures.append("evidence")
            return None
    except Exception as exc:
        failures.append("evidence")
        logger.warning("Focused source reading unavailable: %s.", type(exc).__name__)
        return None
    keys |= _paper_keys(candidate.model_copy(update={"url": evidence.source_url}))
    if keys & seen or self.focused_paper_seen(keys):
        return None
    try:
        assessment = await self.assess_focused_idea_paper(day, context, candidate, evidence)
        if assessment is None:
            return None
        reason = " ".join(assessment.reason.split())
        excerpt = " ".join(assessment.source_excerpt.split())
        anchor = " ".join(assessment.idea_excerpt.split())
        if not reason:
            return None
        idea_notes = (context.notes, *context.research_fields.values())
        if (not excerpt or excerpt not in " ".join(evidence.text.split()) or len(anchor) < 8
                or not any(anchor in " ".join(note.split()) for note in idea_notes)):
            failures.append("assessment")
            return None
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        failures.append("assessment")
        logger.warning("Focused paper assessment unavailable: %s.", type(exc).__name__)
        return None
    return FocusedPaper(title=candidate.title, url=evidence.source_url, idea=context.idea,
                        reason=reason, search_source=source, keys=keys)
