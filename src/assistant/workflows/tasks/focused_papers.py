"""Find paper leads for watched Ideas and publish the saved daily edition."""

import asyncio
import shlex
import unicodedata
from datetime import datetime
from itertools import zip_longest
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dbos import DBOS

from assistant.components.recommendations.collector.models import SearchDirection
from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.source_policy import is_openreview, primary_candidate
from assistant.components.recommendations.focused import FocusedEdition, FocusedPaper, MAX_FOCUSED_PAPERS
from logger import get_logger, trace_call
from plugins.recommendations.sources.aminer import recommend


CANDIDATES_PER_TOPIC = 4
logger = get_logger("workflows.tasks.focused_papers")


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
async def sync_focused_dashboard(self, day: str) -> None:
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
    except Exception as error:
        status = getattr(error, "status", None)
        logger.warning("Could not sync the Notion focused edition: day=%s error=%s http_status=%s.",
                       day, type(error).__name__, status if isinstance(status, int) else None)


@DBOS.step(name="ResearchWorkflows.sync_focused_research_feed")
async def sync_focused_research_feed(self) -> None:
    """Archive saved editions independently from their searches and Dashboard updates."""
    try:
        feed = self.services.focused_research_feed
        if feed is None:
            return
        editions = self.index.pending_focused_editions(feed.data_source_id)
    except Exception as error:
        logger.warning("Could not read the pending focused archive: error=%s.", type(error).__name__)
        return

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


@DBOS.step(name="ResearchWorkflows.should_refresh_focused_papers")
def should_refresh_focused_papers(self, day: str) -> bool:
    # Recovered schedule triggers may belong to a day before the current watches.
    if not _is_today(day):
        return False
    edition = self.index.focused_edition(day)
    return not (edition and edition.papers)


@DBOS.step(name="ResearchWorkflows.read_focused_topics")
def read_focused_topics(self, day: str):
    return self.services.focused_ideas.list_topics() if _is_today(day) else []


@DBOS.step(name="ResearchWorkflows.search_focused_topic")
@trace_call("step", "search_focused_topic")
async def search_focused_topic(self, public_topic: str, day: str, source: str):
    """Search one public source with only the explicitly selected topic phrase."""
    if not _is_today(day):
        return [], None
    direction = SearchDirection(query=public_topic, breadth="Core", age="year")
    try:
        if source == "aminer":
            api_key = self.services.aminer_api_key
            return (await recommend(direction, CANDIDATES_PER_TOPIC, api_key=api_key) if api_key else []), None
        arxiv_direction = direction.model_copy(update={"query": shlex.join(public_topic.split())})
        papers, _ = await self.services.focused_arxiv.search(
            arxiv_direction, day, CANDIDATES_PER_TOPIC, since="1991-01-01",
        )
        return papers, None
    except Exception as exc:
        logger.warning("Focused search unavailable: source=%s error=%s.", source, type(exc).__name__)
        return [], source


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


@DBOS.step(name="ResearchWorkflows.save_focused_papers")
def save_focused_papers(self, edition: FocusedEdition) -> None:
    if _is_today(edition.day):
        self.index.save_focused_edition(edition)


@DBOS.workflow(name="ResearchWorkflows.focused_papers")
@trace_call("workflow", "focused_papers")
async def focused_papers(self, day: str) -> None:
    """Check current watches on each dispatch until a nonempty edition is saved."""
    if not self.should_refresh_focused_papers(day):
        return
    try:
        topics = self.read_focused_topics(day)
    except Exception as exc:
        logger.warning("Could not read focused Idea watches: %s.", type(exc).__name__)
        self.save_focused_papers(FocusedEdition(day=day, status="unavailable", failures=["ideas"]))
        return
    if not topics:
        self.save_focused_papers(FocusedEdition(day=day, status="no_topics"))
        return

    failures, papers, seen, served = [], [], set(), set()
    for source in ("aminer", "arxiv"):
        uncovered = [topic for topic in topics if topic.idea.url not in served]
        if not uncovered or len(papers) == MAX_FOCUSED_PAPERS:
            break
        searches = []
        for topic in uncovered:
            candidates, failure = await self.search_focused_topic(topic.public_topic, day, source)
            searches.append(candidates)
            if failure:
                failures.append(failure)
        for row in zip_longest(*searches):
            for topic, candidate in zip(uncovered, row, strict=True):
                paper = await _read_lead(self, day, topic, candidate, source, seen, failures)
                if paper is not None:
                    papers.append(paper)
                    seen.update(paper.keys)
                    served.add(topic.idea.url)
                if len(papers) == MAX_FOCUSED_PAPERS:
                    break
            if len(papers) == MAX_FOCUSED_PAPERS:
                break

    status = "ready" if papers else "unavailable" if failures else "no_matches"
    self.save_focused_papers(FocusedEdition(day=day, status=status, papers=papers,
                                           ideas=[topic.idea for topic in topics], failures=list(dict.fromkeys(failures))))


async def _read_lead(self, day, topic, raw_candidate, source, seen, failures):
    if raw_candidate is None or raw_candidate.demo or not _web_host(raw_candidate.url):
        return None
    sources = [source for source in raw_candidate.quality.sources if _web_host(source)]
    quality = raw_candidate.quality.model_copy(update={"sources": sources})
    candidate = primary_candidate(raw_candidate.model_copy(update={"quality": quality}))
    if candidate is None or not _web_host(candidate.url):
        return None
    keys = _paper_keys(candidate)
    if keys & seen or self.focused_paper_seen(keys):
        return None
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
        assessment = await self.assess_focused_paper(day, topic.question, candidate, evidence)
        if assessment is None:
            return None
        reason = " ".join(assessment.reason.split())
        excerpt = " ".join(assessment.source_excerpt.split())
        if not reason:
            return None
        if not excerpt or excerpt not in " ".join(evidence.text.split()):
            failures.append("assessment")
            return None
    except Exception as exc:
        failures.append("assessment")
        logger.warning("Focused paper assessment unavailable: %s.", type(exc).__name__)
        return None
    return FocusedPaper(title=candidate.title, url=evidence.source_url, idea=topic.idea,
                        reason=reason, search_source=source, keys=keys)
