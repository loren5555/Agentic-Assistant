"""Checkpoint acquisition inputs, source work and reusable search directions.

Interests, rolling publication coverage and available Pool stock enter a bounded
Collector request. Weekly directions are retained locally for six cheap daily scans.
Source failures stay visible; the editorial workflow may still use existing stock.
"""

import json
from collections import Counter

from dbos import DBOS
from assistant.components.recommendations.collector.models import (
    CollectionRequest,
    CollectionResult,
    SearchDirection,
)
from assistant.components.recommendations.collector.policy import (
    coverage_table,
    age_bucket,
)
from logger import trace_call


@DBOS.step(name="ResearchWorkflows.collection_brief")
@trace_call("step", "prepare_collection")
def collection_brief(self, day, mode, interests):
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
        self.settings.selected_count,
    )
    stock = Counter(
        (entry.candidate.breadth, age_bucket(entry.candidate.published_date, day))
        for entry in entries
    )
    for cell in cells:
        cell.available = stock[(cell.breadth, cell.age)]
    plan_path = self.directory / "collector-directions.json"
    directions = (
        [
            SearchDirection.model_validate(item)
            for item in json.loads(plan_path.read_text())["directions"]
        ]
        if plan_path.exists()
        else []
    )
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
        max_queries=policy.max_queries,
        max_candidates=policy.max_candidates,
    )


@DBOS.step(name="ResearchWorkflows.collect")
@trace_call("step", "collect_research")
async def collect(self, request: CollectionRequest) -> CollectionResult:
    """Checkpoint the whole acquisition, including Codex telemetry and source limits."""
    self.logger.info("Research collection started: mode=%s.", request.mode)
    result = await self.services.collector(request.mode).collect(request)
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
        translated = await self.services.recommender.translate_pool([candidate], catalog)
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
    timeouts = 0
    for candidate in pending:
        prepared, error = await self.prepare_candidate(candidate, catalog)
        if prepared is None:
            timeouts += error == "TimeoutError"
            result.discovery.source_failures[f"display:{candidate.id}"] = f"{error}: {candidate.title}"
        else:
            ready.append(prepared)
    summary = f"Pool preparation: discovered={len(pending)} prepared={len(ready)} timed_out={timeouts}."
    result.discovery.notes.append(summary)
    self.logger.info(summary)
    result.discovery.candidates = ready
    return result


@DBOS.step(name="ResearchWorkflows.save_directions")
@trace_call("step", "save_collection_directions")
def save_directions(self, result: CollectionResult, day: str) -> None:
    """Save weekly reusable queries atomically; daily refresh does not replace them."""
    if result.mode != "deep" or not result.directions:
        return
    self.directory.mkdir(parents=True, exist_ok=True)
    path = self.directory / "collector-directions.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {"day": day, "directions": [d.model_dump() for d in result.directions]},
            ensure_ascii=False,
            indent=2,
        )
    )
    temporary.replace(path)
    self.logger.info(
        "Weekly search directions saved: directions=%d.", len(result.directions)
    )


@DBOS.step(name="ResearchWorkflows.read_pool")
@trace_call("step", "read_pool")
def read_pool(self):
    """Load current eligible entries for a new edition, including earlier batches."""
    return self.services.discovery_pool.read_candidates()
