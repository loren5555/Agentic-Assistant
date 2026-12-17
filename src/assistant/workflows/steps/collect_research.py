"""Checkpoint acquisition inputs, source work and reusable search directions.

Interests, rolling publication coverage and available Pool stock enter a bounded
Collector request. Weekly directions are retained locally for six cheap daily scans.
Source failures stay visible; the editorial workflow may still use existing stock.
"""

import json
from shlex import join as join_query
from collections import Counter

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
from assistant.components.recommendations.focused_queries import focused_queries
from logger import trace_call
from plugins._shared.chatgpt import ChatGPTAuthError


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
    requested_columns = list(CATEGORIES) if columns is None else list(dict.fromkeys(columns))
    active_topics = []
    focus_note = ""
    if "Mainline Deep Read" in requested_columns:
        try:
            ideas = getattr(self.services, "focused_ideas", None)
            if ideas is not None:
                active_topics = ideas.list_public_topics()
        except Exception as error:
            focus_note = f"Could not read public topics for watched Ideas ({type(error).__name__}); using recommendation interests."
            self.logger.warning(focus_note)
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
        columns=requested_columns,
        targeted=columns is not None,
        active_topics=active_topics,
        focus_note=focus_note,
        frontier_days=policy.frontier_days,
    )


@DBOS.step(name="ResearchWorkflows.collect")
@trace_call("step", "collect_research")
async def collect(self, request: CollectionRequest) -> CollectionResult:
    """Checkpoint the whole acquisition, including Codex telemetry and source limits."""
    self.logger.info("Research collection started: mode=%s.", request.mode)
    try:
        if ("Mainline Deep Read" in getattr(request, "columns", CATEGORIES)
                and not getattr(request, "active_topics", [])):
            request = await prepare_active_focus(self, request)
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
            mode=request.mode, directions=[], failures=failures,
            discovery=DiscoveryResult(
                candidates=[], notes=[detail], source_failures=failures,
                process=getattr(error, "process", None),
                column_reports={column: ColumnCollectionReport(failures=[detail]) for column in request.columns},
            ),
        )
    result.discovery.active_topics = list(getattr(request, "active_topics", []))
    self.logger.info(
        "Research collection completed: mode=%s candidates=%d failures=%d.",
        request.mode,
        len(result.discovery.candidates),
        len(result.failures),
    )
    return result


async def prepare_active_focus(self, request: CollectionRequest) -> CollectionRequest:
    """Reuse focused planning and give public sources only the vetted search terms."""
    note = getattr(request, "focus_note", "")
    topics = []
    try:
        ideas = getattr(self.services, "focused_ideas", None)
        contexts, incomplete = ideas.list_watched_ideas() if ideas is not None else ([], False)
        for context in contexts:
            try:
                plan = await self.services.recommender.plan_focused_search(context)
                topics = [join_query(group) for group in focused_queries(context, plan.groups)]
            except ChatGPTAuthError:
                raise
            except Exception as error:
                incomplete = True
                self.logger.warning("Mainline focused planning failed (%s).", type(error).__name__)
                continue
            if topics:
                note = "Using public search terms derived from an active watched Idea."
                break
        if not topics and not note:
            note = ("Active watch context or focus planning was incomplete; using recommendation interests."
                    if incomplete else "No public terms available for an active watch; using recommendation interests.")
    except ChatGPTAuthError:
        raise
    except Exception as error:
        note = f"Active watch focus was unavailable ({type(error).__name__}); using recommendation interests."
        self.logger.warning(note)
    return request.model_copy(update={"active_topics": topics, "focus_note": note})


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
