"""Run acquisition before the shared daily newspaper edition.

Two DBOS schedules submit deep/light dispatches. Deep acquisition is reused within
an ISO week; light acquisition is reused within a day. Edition identity is shared
across both modes so collecting twice cannot publish a second daily newspaper.
"""

from datetime import date
import hashlib
import json

from dbos import DBOS
from assistant.components.recommendations.tracking import period
from assistant.runtime.recovery import invoke
from logger import trace_call
from plugins._shared.chatgpt import ChatGPTAuthError


@DBOS.workflow(name="ResearchWorkflows.collect_research")
@trace_call("workflow", "collect_research")
async def collect_research(self, day: str, mode: str):
    """Collect a reusable research batch with independently retained checkpoints."""
    interests = self.read_preferences()
    request = self.collection_brief(day, mode, interests)
    result = await self.collect(request)
    result = await self.prepare_pool_display(result)
    self.save_directions(result, day)
    return result


@DBOS.workflow(name="ResearchWorkflows.store_collection")
@trace_call("workflow", "store_collection")
async def store_collection(self, discovery, day: str):
    """Merge one acquired batch even when today's edition is already published."""
    entries = self.refresh_pool(discovery.candidates, day)
    retained = {entry.candidate.id for entry in entries}
    from assistant.components.recommendations.discovery.identity import candidate_identity
    return sum(candidate_identity(candidate) in retained for candidate in discovery.candidates)


def collection_mode(day: str, requested: str, deep_weekday: int) -> str:
    """Resolve the same intensity for independent exploration and tracking."""
    if requested == "auto":
        return "deep" if date.fromisoformat(day).weekday() == deep_weekday else "light"
    if requested not in {"deep", "light"}:
        raise ValueError(f"Unknown collection mode: {requested}")
    return requested


def edition_policy_key(settings) -> str:
    """Keep the pre-upgrade daily edition key across acquisition-only changes."""
    policy = settings.model_dump(exclude={"focused_target_count"})
    # Preserve the original default representation used in persisted workflow IDs.
    policy["collector"].pop("deep_max_queries", None)
    policy["collector"]["light_provider"] = "local"
    encoded = json.dumps(policy, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()[:12]


@DBOS.workflow(name="ResearchWorkflows.daily_newspaper")
@trace_call("workflow", "daily_newspaper")
async def daily_newspaper(self, day: str, mode: str = "auto"):
    """Await the selected collector, then publish one quality-gated daily edition."""
    if self.demo:
        return await self.recommend_papers(day)
    mode = collection_mode(day, mode, self.settings.collector.deep_weekday)
    batch = period(day, mode)
    self.logger.info("Daily newspaper started: day=%s collection_mode=%s.", day, mode)
    try:
        collection = await invoke(
            f"collection:v1:{mode}:{batch}", self.collect_research, day, mode
        )
        discovery = collection.discovery
    except ChatGPTAuthError:
        raise
    except Exception as error:
        from assistant.components.recommendations.discovery.models import (
            DiscoveryResult,
        )

        self.logger.exception("Collection failed; trying the existing Pool.")
        discovery = DiscoveryResult(
            candidates=[],
            notes=["Collector failed; existing Pool remains eligible"],
            source_failures={"collector": f"{type(error).__name__}: {error}"},
        )
        discovery.process = getattr(error, "process", None)
    if discovery.candidates:
        stored = await invoke(f"pool:collection-v1:{mode}:{batch}", self.store_collection, discovery, day)
        if stored is not None:
            discovery.notes.append(f"Prepared candidates retained in Pool: {stored}.")
            self.logger.info("Prepared candidates retained in Pool: %d.", stored)
    # Changing the independent watched-Idea target must not reopen today's broad edition.
    policy_key = edition_policy_key(self.settings)
    result = await invoke(
        f"edition:collector-v1:{day}:{policy_key}",
        self.recommend_papers,
        day,
        discovery,
    )
    self.logger.info(
        "Daily newspaper completed: mode=%s published=%d.", mode, len(result.published)
    )
    return result
