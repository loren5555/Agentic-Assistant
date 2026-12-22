"""Acquire public research per watch, with private history and shared verified papers."""

import shlex

from dbos import DBOS

from assistant.components.recommendations.collector.models import CollectionRequest, CollectionResult
from assistant.components.recommendations.discovery.models import DiscoveryResult, PaperCandidate, ResearchInterest
from assistant.components.recommendations.focused import FocusedIdeaContext
from assistant.components.recommendations.focused_queries import focused_queries
from assistant.components.recommendations.tracking import paper_keys, period
from assistant.components.recommendations.tracking_context import prepare_tracking
from logger import trace_call
from plugins._shared.chatgpt import ChatGPTAuthError


@DBOS.step(name="ResearchWorkflows.tracking_batch")
def tracking_batch(self, day: str, mode: str, idea_key: str, fingerprint: str) -> CollectionResult | None:
    """Reuse this period's acquisition only while the research record is unchanged."""
    batch = self.index.tracking_history(idea_key).batches.get(mode)
    if batch and batch.period == period(day, mode) and batch.fingerprint == fingerprint:
        return batch.result


@DBOS.step(name="ResearchWorkflows.extract_tracking_topics")
@trace_call("step", "extract_tracking_topics")
async def extract_tracking_topics(self, context: FocusedIdeaContext):
    """Retain the original step solely for historical tracking workflow replays."""
    observation = {"idea": context.idea}
    try:
        groups = (await self.services.extract_tracking_topics(context)).groups
    except ChatGPTAuthError as exc:
        if not focused_queries(context, []):
            raise
        observation["error_type"] = type(exc).__name__
        groups = []
    except Exception as exc:
        observation["error_type"] = type(exc).__name__
        self.logger.warning("Tracking topic extraction failed (%s).", type(exc).__name__)
        groups = []
    topics = focused_queries(context, groups)
    return topics, not topics or not groups, observation


@DBOS.step(name="ResearchWorkflows.tracking_brief")
def tracking_brief(self, day: str, mode: str, idea_key: str, groups, *,
                   context: FocusedIdeaContext | None = None) -> CollectionRequest:
    """Prepare one watch locally, retaining the old public-only request for replay."""
    excerpts, privacy_filter = None, ""
    if context is not None:
        excerpts, privacy_filter, groups = prepare_tracking(context)
    policy = self.settings.collector
    history = self.index.tracking_history(idea_key)
    return CollectionRequest(
        purpose="tracking", day=day, mode=mode, columns=["Mainline Deep Read"], interests=[], coverage=[],
        active_topics=[shlex.join(group) for group in groups],
        research_context=excerpts, privacy_filter=privacy_filter,
        directions=history.directions, recent_queries=history.recent_queries,
        pool=history.known[:policy.context_pool_size], max_queries=policy.query_budget(mode),
        max_candidates=policy.max_candidates, frontier_days=policy.frontier_days,
    )


@DBOS.step(name="ResearchWorkflows.collect_tracking")
@trace_call("step", "collect_tracking")
async def collect_tracking(self, request: CollectionRequest) -> CollectionResult:
    """Keep one watch's acquisition problem visible without losing another watch."""
    excerpts = getattr(request, "research_context", None)
    if not (request.active_topics or excerpts) or request.purpose != "tracking":
        raise ValueError("Tracking requires a research excerpt or a public topic")
    try:
        if excerpts is None:
            collector = self.services.collector(request.mode)
        else:
            collector = self.services.collector(request.mode, tracking=True)
        result = await collector.collect(request)
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        failures = {"collector": type(exc).__name__}
        self.logger.warning("Tracking acquisition failed: mode=%s error=%s.", request.mode, type(exc).__name__)
        result = CollectionResult(
            purpose="tracking", mode=request.mode, directions=[], failures=failures,
            discovery=DiscoveryResult(
                candidates=[], notes=[], source_failures=failures,
                process=getattr(exc, "process", None) if excerpts is None else None,
            ),
        )
    result.purpose = "tracking"
    if excerpts is None or not result.discovery.active_topics:
        result.discovery.active_topics = request.active_topics
    return result


@DBOS.step(name="ResearchWorkflows.save_tracking_history")
def save_tracking_history(self, day: str, idea_key: str, fingerprint: str, result: CollectionResult) -> dict:
    """Store the public acquisition before ranking, reading or publication."""
    history = self.index.save_tracking_history(
        idea_key, day, fingerprint, result, self.settings.collector.context_pool_size,
    )
    return {"mode": result.mode, "purpose": "tracking", "known": len(history.known),
            "directions": len(history.directions), "recent_queries": len(history.recent_queries)}


@DBOS.step(name="ResearchWorkflows.read_tracking_pool")
def read_tracking_pool(self) -> tuple[list[PaperCandidate], set[str], bool]:
    """Respect exclusions even when a fresh search rediscovers a dismissed paper."""
    blocked = set()
    try:
        pool = self.services.discovery_pool
        for entry in pool.read_feedback():
            if entry.feedback == "Not Interested" or entry.selected:
                blocked.update(paper_keys(entry.candidate))
        return self._available_candidates(pool.read_candidates()), blocked, False
    except Exception as exc:
        self.logger.warning("Tracking Pool read failed (%s).", type(exc).__name__)
        return [], blocked, True


@DBOS.step(name="ResearchWorkflows.rank_tracking")
@trace_call("step", "rank_tracking")
async def rank_tracking(self, candidates: list[PaperCandidate], topics: list[str]) -> list[PaperCandidate]:
    """Use per-watch relevance without applying the broad edition's coverage goals."""
    interests = [ResearchInterest(id=f"topic:{i}", title=topic) for i, topic in enumerate(topics)]
    ids = await self.services.recommender.rank(candidates, interests)
    remaining = {candidate.id: candidate for candidate in candidates}
    ranked = [remaining.pop(identity) for identity in ids if identity in remaining]
    return ranked + list(remaining.values())


@DBOS.step(name="ResearchWorkflows.store_tracking_pool")
def store_tracking_pool(self, day: str, records: list[PaperCandidate]) -> dict:
    """Merge verified bibliography and report incomplete writes independently."""
    receipt = {"submitted": len(records), "retained": 0, "failure": ""}
    try:
        retained = self.services.discovery_pool.refresh(records, day, self.settings.pool_size)
        keys = set().union(*(paper_keys(entry.candidate) for entry in retained))
        receipt["retained"] = sum(bool(paper_keys(record) & keys) for record in records)
        if receipt["retained"] < len(records):
            receipt["failure"] = "partial"
    except Exception as exc:
        receipt["failure"] = type(exc).__name__
        self.logger.warning("Tracking Pool merge failed (%s).", type(exc).__name__)
    return receipt
