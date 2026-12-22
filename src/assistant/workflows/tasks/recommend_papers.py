"""Discover and publish daily recommendations independently of Workbench.

Input origin:
    Initial recommendation topics, optional preference feedback, fresh searches
    and the accumulated Discovery Pool; no approved research direction is required.
Output destination:
    Qualified real recommendations go directly to Research Feed and a local report.
    Optional likes personalize discovery; explicit Follow Up requests enter task intake.
Responsibility:
    Refresh a broad visible pool, rank its metadata, inspect promising sources
    and publish a small edition with long-term cross-disciplinary exploration. Zero publication
    is valid. Demo fixtures skip live interest reads, model assessment and Feed writes.
    Provider internals may use multiple evidence steps without exposing that detail
    in the business diagram.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
import hashlib
import json

from dbos import DBOS, DBOSConfiguredInstance

from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.tracking import paper_keys
from assistant.components.recommendations.collector.policy import coverage_table, balanced_order
from assistant.workflows.steps import collect_research as collection_steps
from assistant.workflows.steps import track_research as tracking_steps
from assistant.workflows.tasks import focused_papers as focused_tasks
from assistant.workflows.tasks import research_newspaper as newspaper_tasks
from assistant.components.data.discovery_pool.models import DiscoveryEntry
from assistant.components.recommendations.recommender.models import (
    CATEGORIES, ColumnEditionReport, EditionItem, Recommendation, RecommendationAssessment,
    RecommendationRun, visual_details,
)
from assistant.components.recommendations.recommender.policy import (
    COLUMN_PURPOSES, column_order, has_substantive_evidence,
)
from assistant.components.recommendations.discovery.models import DiscoveryResult, PaperCandidate, ResearchInterest
from assistant.components.recommendations.evidence_reader.models import (
    PaperEvidence, is_primary_evidence_url, resolved_candidate,
)
from assistant.runtime.index import WorkIndex
from assistant.runtime.services import Services
from logger import get_logger, trace_call
from plugins._shared.chatgpt import ChatGPTAuthError
from plugins._shared.notion.excerpts import report_data, report_text
from assistant.components.recommendations.discovery.source_policy import is_public_web_url, primary_candidate


@dataclass
class EditionScreening:
    """Preserve read identities and qualified candidates across both acquisition passes."""

    examined: set[str] = field(default_factory=set)
    verified: set[str] = field(default_factory=set)
    qualified: list[Recommendation] = field(default_factory=list)


@DBOS.dbos_class("ResearchWorkflows")
class RecommendationWorkflows(DBOSConfiguredInstance):
    """Own autonomous daily evidence gates and recommendation publications.

    Attributes:
        services: Replaceable discovery, reading, assessment, and storage services.
        index: Application-owned mappings, not DBOS's system tables.
        directory: Local report directory.
        maxima: Upper bounds for each recommendation category.
        demo: Whether to prohibit production publication and use offline assessment.
        recent_days: Publication window required for Frontier Radar selections.
    """

    def __init__(self, services: Services, index: WorkIndex, directory: Path,
                 maxima: dict[str, int]) -> None:
        """Bind capabilities without starting discovery or accessing Notion.

        Args:
            services: Lazy provider implementations.
            index: Local source/publication index.
            directory: Parent directory for readable run reports.
            maxima: Configurable daily upper bounds. Other categories use the edition cap.
        """
        super().__init__("research")
        self.services = services
        self.index = index
        self.directory = directory
        self.settings = services.config.runtime.recommendations
        self.maxima = {category: self.settings.selected_count for category in CATEGORIES}
        self.maxima.update(maxima)
        self.demo = services.config.providers.discovery == "demo"
        self.recent_days = self.settings.collector.frontier_days
        self.logger = get_logger("workflows.tasks.recommend_papers")

    collection_brief = collection_steps.collection_brief
    read_pool = collection_steps.read_pool
    collect = collection_steps.collect
    pool_catalog = collection_steps.pool_catalog
    prepare_candidate = collection_steps.prepare_candidate
    prepare_pool_display = collection_steps.prepare_pool_display
    save_directions = collection_steps.save_directions
    collect_research = newspaper_tasks.collect_research
    store_collection = newspaper_tasks.store_collection
    daily_newspaper = newspaper_tasks.daily_newspaper
    finish_focused_papers = focused_tasks.finish_focused_papers
    focused_papers = focused_tasks.focused_papers
    should_refresh_focused_papers = focused_tasks.should_refresh_focused_papers
    read_focused_topics = focused_tasks.read_focused_topics
    read_focused_ideas = focused_tasks.read_focused_ideas
    tracking_batch = tracking_steps.tracking_batch
    extract_tracking_topics = tracking_steps.extract_tracking_topics
    tracking_brief = tracking_steps.tracking_brief
    collect_tracking = tracking_steps.collect_tracking
    save_tracking_history = tracking_steps.save_tracking_history
    read_tracking_pool = tracking_steps.read_tracking_pool
    rank_tracking = tracking_steps.rank_tracking
    store_tracking_pool = tracking_steps.store_tracking_pool
    plan_focused_queries = focused_tasks.plan_focused_queries
    search_focused_topic = focused_tasks.search_focused_topic
    search_focused_group = focused_tasks.search_focused_group
    focused_paper_seen = focused_tasks.focused_paper_seen
    read_focused_evidence = focused_tasks.read_focused_evidence
    assess_focused_paper = focused_tasks.assess_focused_paper
    assess_focused_idea_paper = focused_tasks.assess_focused_idea_paper
    write_focused_article = focused_tasks.write_focused_article
    save_focused_papers = focused_tasks.save_focused_papers
    sync_focused_dashboard = focused_tasks.sync_focused_dashboard
    sync_focused_research_feed = focused_tasks.sync_focused_research_feed

    @DBOS.workflow(name="ResearchWorkflows.recommendations")
    @trace_call("workflow", "recommend_papers")
    async def recommend_papers(self, day: str, supplied_discovery: DiscoveryResult | None = None) -> RecommendationRun:
        """Run one day's bounded recommendations with resumable provider calls.

        Args:
            day: Shanghai date; callers use one deterministic workflow ID per day.

        Returns:
            Report of actual publications, failures, exclusions, and selected fixtures.
        """
        report = RecommendationRun(demo=self.demo, columns={column: ColumnEditionReport() for column in CATEGORIES})
        interests = [] if self.demo else self.read_preferences()
        discovery_error = None
        try:
            discovery = supplied_discovery if supplied_discovery is not None else await self.discover(interests, day)
        except Exception as error:
            self._source_failure(report, "discovery", error)
            if self.demo:
                raise
            discovery_error = error
            discovery = DiscoveryResult(candidates=[], notes=["Search failed. Selecting from the existing discovery cache"])
            self.logger.warning("Search unavailable. Trying the accumulated Discovery Pool.")
        report.source_failures.update(getattr(discovery, "source_failures", {}))
        report.discovery = discovery
        entries = []
        if not self.demo:
            entries = (self.refresh_pool(discovery.candidates, day)
                       if supplied_discovery is None else self.read_pool())
        report.pool_count = len(entries)
        if discovery_error is not None and not entries:
            await self._record_report(day, report, record_event=False)
            raise discovery_error

        candidates = discovery.candidates if self.demo else self._available_candidates(entries)
        columns = [column for column in CATEGORIES if self.maxima[column] > 0]
        counts = dict.fromkeys(CATEGORIES, 0)
        screening = EditionScreening()
        edition_policy = ResearchInterest(
            id="edition-policy", title="Edition date and evidence scope",
            description=(f"Recommendation date {day}. Frontier Radar requires a first public or primary "
                         f"publication date within {self.recent_days} days. Mainline Deep Read requires "
                         "substantive primary material that answers a current question."),
        )
        context = self._assessment_context([*interests, edition_policy], report)
        budget = self.settings.reading_budget
        cap = min(self.settings.selected_count, sum(self.maxima[column] for column in columns))
        target = min(max(self.settings.minimum_count, len(columns)), cap)
        # Preserve one initial look per enabled column before reserving refill reads.
        reserved = min(len(columns), max(0, budget - len(columns)), max(1, budget // 3)) if not self.demo else 0
        ranked = await self._rank_for_edition(candidates, columns, interests, day, report) if columns else []
        limit = min(budget - reserved, target)
        missing = columns
        while columns:
            await self._screen(ranked, limit, day, context, report, screening)
            await self._fill_columns(columns, screening.qualified, entries, counts, day, report)
            missing = [column for column in columns if not counts[column]]
            if not missing:
                await self._publish_remaining(screening.qualified, entries, counts, day, report, cap)
            if len(report.selected) >= target or report.reading_attempts >= budget:
                break

            ranked = [candidate for candidate in ranked if candidate_identity(candidate) not in screening.examined]
            if not self.demo and report.supplemental_discovery is None and (missing or not ranked):
                requested = missing or [column for column in columns if counts[column] < self.maxima[column]]
                entries, fresh = await self._refill(day, interests, requested, entries, screening, report)
                ranked = fresh + ranked
                context = self._assessment_context([*interests, edition_policy], report)
            if not ranked:
                break
            # Review one more round across columns. Keep strong results from the
            # round that meets the target without starting a round to reach the cap.
            limit = min(budget, report.reading_attempts + len(columns))

        if missing:
            # Extra reads for a persistently missing column should not swell
            # the edition with repeated coverage from the other columns.
            await self._publish_remaining(screening.qualified, entries, counts, day, report, target)

        for column in CATEGORIES:
            if self.maxima[column] <= 0:
                report.columns[column].notes.append("该栏配置的发布上限为零。")
            elif not counts[column]:
                report.columns[column].notes.append("本轮该栏没有发布。")
                if len(report.selected) >= self.settings.selected_count:
                    report.columns[column].notes.append("本日入选总数已达到上限。")
                elif report.reading_attempts >= budget:
                    report.columns[column].notes.append(f"本轮已用完 {budget} 个候选的阅读额度。")
                elif not report.columns[column].qualified:
                    report.columns[column].notes.append("已检查的材料中没有达到该栏要求的条目。")
        await self.save_report(day, report)
        self.logger.info("Recommendation run completed: reads=%d selected=%d published=%d failed_sources=%d.",
                         report.reading_attempts, len(report.selected), len(report.published), len(report.source_failures))
        return report

    @staticmethod
    def _available_candidates(entries: list[DiscoveryEntry]) -> list[PaperCandidate]:
        return [entry.candidate for entry in entries if not entry.selected and entry.feedback != "Not Interested"]

    @staticmethod
    def _active_topics(report: RecommendationRun) -> list[str]:
        return list(dict.fromkeys(topic for discovery in (report.discovery, report.supplemental_discovery)
                                  for topic in getattr(discovery, "active_topics", [])))

    def _assessment_context(self, interests: list[ResearchInterest], report: RecommendationRun) -> list[ResearchInterest]:
        topics = [ResearchInterest(id=f"active-research-topic:{index}", title=topic,
                                   description="Public focus of a currently watched research Idea.")
                  for index, topic in enumerate(self._active_topics(report))]
        return [*topics, *interests]

    @staticmethod
    def _source_failure(report: RecommendationRun, key: str, error: Exception) -> None:
        report.source_failures[key] = f"{type(error).__name__}: {error}"
        if getattr(error, "process", None) is not None:
            report.failed_processes[key] = error.process

    @staticmethod
    def _reject(report: RecommendationRun, candidate: PaperCandidate, reason: str, category=None) -> None:
        report.rejected[candidate.id] = reason
        columns = [category] if category else getattr(candidate, "column_hints", [])
        for column in columns:
            if column in report.columns:
                report.columns[column].rejected.append(EditionItem(title=candidate.title, url=candidate.url, detail=reason))

    async def _rank_for_edition(self, candidates, columns, interests, day, report):
        supported = []
        for candidate in candidates:
            prepared = primary_candidate(candidate, allow_title_lookup=True)
            if prepared is not None:
                supported.append(prepared)
            else:
                self._reject(report, candidate, "Independent primary source or a usable title required")
        if self.demo or not supported:
            return supported
        try:
            ranked = await self.rank(supported, interests, day)
        except Exception as error:
            self._source_failure(report, "ranking", error)
            await self._record_report(day, report, record_event=False)
            raise
        return column_order(ranked, columns)

    async def _supplement(self, day, interests, columns, report):
        request = self.collection_brief(day, "light", interests, columns)
        acquired = await self.collect(request)
        prepared = await self.prepare_pool_display(acquired)
        discovery = prepared.discovery
        report.supplemental_discovery = discovery
        report.source_failures.update({f"refill:{key}": reason for key, reason in discovery.source_failures.items()})
        return discovery.candidates

    async def _refill(self, day, interests, columns, entries, screening, report):
        """Prioritize fresh leads for gaps without losing the remaining Pool shortlist."""
        supplemental = await self._supplement(day, interests, columns, report)
        if supplemental:
            entries = self.refresh_pool(supplemental, day)
            report.pool_count = len(entries)
            supplemental_ids = {candidate_identity(candidate) for candidate in supplemental} - screening.examined
            fresh = [candidate for candidate in self._available_candidates(entries)
                     if candidate_identity(candidate) in supplemental_ids]
            if fresh:
                return entries, await self._rank_for_edition(fresh, columns, interests, day, report)
        for column in columns:
            report.columns[column].notes.append("补采未带来尚未检查且可用的新候选。")
        return entries, []

    async def _screen(self, candidates, limit, day, context, report, screening):
        for candidate in candidates:
            if report.reading_attempts >= limit:
                break
            lead = candidate_identity(candidate)
            if lead in screening.examined:
                continue
            screening.examined.add(lead)
            if lead in screening.verified or (candidate.url and not self.demo and not candidate.demo
                                              and self.find_duplicate(candidate)):
                self._reject(report, candidate, "Previously published or already examined source")
                continue
            report.reading_attempts += 1
            evidence = await self.read(candidate)
            report.evidence[candidate.id] = evidence
            if evidence.failure:
                report.source_failures[candidate.id] = evidence.failure
                if evidence.process is not None:
                    report.failed_processes[candidate.id] = evidence.process
            if not evidence.primary_source or not evidence.text.strip():
                self._reject(report, candidate, "Accessible primary evidence required")
                continue

            lead_metadata = candidate
            candidate = resolved_candidate(lead_metadata, evidence)
            identities = {candidate_identity(candidate)}
            if candidate.url:
                identities.add(candidate_identity(candidate.model_copy(update={"doi": ""})))
            usable_url = candidate.url if self.demo or candidate.demo else is_public_web_url(candidate.url)
            if not usable_url or identities.intersection(screening.verified):
                self._reject(report, candidate, "Independent source identity missing or already examined")
                continue
            screening.verified.update(identities)
            if (not self.demo and not candidate.demo
                    and (candidate.url, candidate.doi) != (lead_metadata.url, lead_metadata.doi)):
                if self.find_duplicate(candidate):
                    self._reject(report, candidate, "Previously published under the resolved primary source")
                    continue
            try:
                assessment = await self.assess(candidate, evidence, context)
            except Exception as error:
                report.pending_recovery[candidate.id] = f"Assessment failed: {type(error).__name__}: {error}"
                await self._record_report(day, report, record_event=False)
                raise
            rejected = self._evidence_rejection(candidate, lead_metadata, evidence, assessment, day)
            if rejected:
                self._reject(report, candidate, rejected, assessment.category)
                continue
            screening.qualified.append(Recommendation(candidate=candidate, evidence=evidence, assessment=assessment, day=day))
            detail = assessment.reason
            if assessment.category == "Frontier Radar":
                detail = f"{candidate.published_date} · {detail}"
            elif assessment.category == "Mainline Deep Read":
                detail = f"{assessment.research_question} · {evidence.reading_scope} · {detail}"
            report.columns[assessment.category].qualified.append(EditionItem(
                title=candidate.title, url=evidence.source_url or candidate.url, detail=detail,
            ))

    def _evidence_rejection(self, candidate, lead_metadata, evidence, assessment, day):
        category = assessment.category
        if not assessment.qualified or category is None:
            return assessment.reason or "No column qualified"
        if category == "Frontier Radar":
            try:
                published = date.fromisoformat(candidate.published_date)
            except ValueError:
                return "Frontier Radar requires an attributable original publication date"
            end = date.fromisoformat(day)
            if not end - timedelta(days=self.recent_days - 1) <= published <= end:
                return "Original publication date outside the Frontier Radar window"
            resolved = getattr(evidence, "resolved_source", None)
            if (resolved is not None
                    and resolved.matches(lead_metadata, evidence.quality.authors, content_url=evidence.source_url)
                    and resolved.attributable_date() == candidate.published_date):
                return ""
            sources = set(lead_metadata.discovery_sources)
            arxiv_id = candidate_identity(lead_metadata.model_copy(update={"doi": ""}))
            if not ("arxiv" in sources and "codex" not in sources and arxiv_id.startswith("arxiv:")
                    and lead_metadata.published_date == candidate.published_date):
                return "Frontier Radar requires a date verified by an original record or the arXiv API"
        if category == "Mainline Deep Read":
            if not has_substantive_evidence(evidence):
                return "Mainline Deep Read requires substantive primary material"
            if not getattr(assessment, "research_question", "").strip():
                return "Mainline Deep Read requires a concrete current research question"
        if category == "Exceptional Event":
            if not evidence.source_url or getattr(assessment, "official_source_url", "") != evidence.source_url:
                return "Exceptional Event requires an official source for the specific event"
        return ""

    async def _fill_columns(self, columns, qualified, entries, counts, day, report):
        for column in columns:
            if len(report.selected) >= self.settings.selected_count:
                break
            if counts[column]:
                continue
            for recommendation in qualified:
                if recommendation.assessment.category == column:
                    if await self._publish_one(recommendation, entries, counts, day, report):
                        break

    async def _publish_remaining(self, qualified, entries, counts, day, report, limit):
        """Use already assessed articles once each column has had a chance."""
        for recommendation in qualified:
            if len(report.selected) >= limit:
                break
            category = recommendation.assessment.category
            if counts[category] < self.maxima[category]:
                await self._publish_one(recommendation, entries, counts, day, report)

    async def _publish_one(self, recommendation, entries, counts, day, report) -> bool:
        candidate = recommendation.candidate
        category = recommendation.assessment.category
        if any(published.candidate.id == candidate.id for published in report.selected):
            return False
        if self.demo or candidate.demo:
            report.selected.append(recommendation)
            report.demo = True
            counts[category] += 1
            return True
        if candidate.id in report.rejected:
            return False
        try:
            recommendation.evidence = await self.prepare_article(recommendation)
            manuscript = await self.write_feed(recommendation)
            if isinstance(manuscript, str):
                raise ValueError(manuscript)
            recommendation.manuscript = manuscript
            if not recommendation.manuscript.ready_to_publish:
                raise ValueError(recommendation.manuscript.missing_material or "Insufficient material for a standalone article")
        except ChatGPTAuthError:
            raise
        except Exception as error:
            self._source_failure(report, candidate.id, error)
            self._reject(report, candidate, f"Article writing failed: {type(error).__name__}: {error}", category)
            self.logger.exception("Article writing failed: %s. Continuing candidates.", candidate.title)
            return False
        receipt = await self.publish(recommendation, day, report)
        if isinstance(receipt, str):
            # A replayed DBOS step or a legacy adapter can only confirm the page URL.
            detail = visual_details(manuscript, "已确认正文链接，发布记录未提供封面状态")
            receipt = EditionItem(title=candidate.title, url=receipt, detail=report_text(detail))
        report.selected.append(recommendation)
        report.published.append(receipt.url)
        report.columns[category].published.append(receipt)
        counts[category] += 1
        entry = next((entry for entry in entries if entry.candidate.id == candidate.id), None)
        if entry is not None:
            self.mark_selected(entry)
        return True

    @DBOS.step(name="ResearchWorkflows.read_preferences")
    @trace_call("step", "read_preferences")
    def read_preferences(self) -> list[ResearchInterest]:
        """Combine initial newspaper topics with automatically learned preferences.

        Returns:
            Weighted recommendation context, independent of approved research work.
        """
        self.logger.info("Reading newspaper topics and optional preference feedback.")
        interests = self.services.recommendation_tags.preferences(self.services.discovery_pool.data_source_id())
        self.logger.info("Recommendation preference context ready: entries=%d.", len(interests))
        return interests

    @DBOS.step(name="ResearchWorkflows.refresh_pool")
    @trace_call("step", "refresh_pool")
    def refresh_pool(self, candidates: list[PaperCandidate], day: str) -> list[DiscoveryEntry]:
        """Merge lightweight search results into the visible discovery cache."""
        return self.services.discovery_pool.refresh(candidates, day, self.settings.pool_size)

    @DBOS.step(name="ResearchWorkflows.rank")
    @trace_call("step", "select_from_pool")
    async def rank(self, candidates: list[PaperCandidate], interests: list[ResearchInterest], day: str) -> list[PaperCandidate]:
        """Rank metadata once, then balance actual long-term editorial coverage."""
        ids = await self.services.recommender.rank(candidates, interests)
        known = {candidate.id: candidate for candidate in candidates}
        ordered = []
        for identity in ids:
            if identity in known:
                ordered.append(known.pop(identity))
        ordered.extend(known.values())
        counts = self.index.coverage_counts(day, self.settings.coverage_days)
        cells = coverage_table(self.settings.exploration, self.settings.ages, counts, self.settings.minimum_count)
        balanced = balanced_order(ordered, cells, day)
        self.logger.info("Pool shortlist prepared: available=%d reading_budget=%d target=%d selected_limit=%d.",
                         len(candidates), self.settings.reading_budget, self.settings.minimum_count,
                         self.settings.selected_count)
        return balanced

    @DBOS.step(name="ResearchWorkflows.mark_selected")
    @trace_call("step", "mark_selected")
    def mark_selected(self, entry: DiscoveryEntry) -> None:
        """Mark a pool entry only after confirmed Feed publication."""
        self.services.discovery_pool.mark_selected(entry)

    @DBOS.step(name="ResearchWorkflows.discover")
    @trace_call("step", "discover")
    async def discover(self, interests: list[ResearchInterest], day: str) -> DiscoveryResult:
        """Checkpoint candidate search separately from subsequent evidence reads.

        Args:
            interests: Current human priorities.
            day: Intended recommendation date, included in the search context.

        Returns:
            Provider-discovered candidates, without quality endorsement.
        """
        self.logger.info("Discovering research candidates: interests=%d demo=%s.", len(interests), self.demo)
        result = await self.services.discovery.discover(interests, day)
        self.logger.info("Discovery completed: candidates=%d.", len(result.candidates))
        return result

    @DBOS.step(name="ResearchWorkflows.read")
    @trace_call("step", "read")
    async def read(self, candidate: PaperCandidate) -> PaperEvidence:
        """Checkpoint one primary reading for both assessment and writing.

        Args:
            candidate: Source identity to retrieve.

        Returns:
            Actual source content, completeness, and any known retrieval failure.
        """
        self.logger.info(
            'Reading candidate evidence: title=%r demo=%s.',
            candidate.title, candidate.demo,
            extra={"details": {'candidate': candidate.id}},
        )
        prepared = primary_candidate(candidate, allow_title_lookup=True)
        try:
            if prepared is None:
                raise ValueError("Independent primary source or a usable title required")
            evidence = await self.services.evidence.read(prepared, for_writing=True)
            evidence.writing_read = "initial"
        except Exception as error:
            evidence = PaperEvidence(primary_source=False, full_text=False, text="", source_url="",
                                     failure=f"{type(error).__name__}: {error}",
                                     process=getattr(error, "process", None))
        self.logger.info(
            'Evidence read: title=%r primary=%s full_text=%s characters=%d retrieval_failure=%s.',
            candidate.title, evidence.primary_source,
            evidence.full_text,
            len(evidence.text),
            bool(evidence.failure),
            extra={"details": {'candidate': candidate.id}},
        )
        return evidence

    @DBOS.step(name="ResearchWorkflows.assess")
    @trace_call("step", "assess")
    async def assess(self, candidate: PaperCandidate, evidence: PaperEvidence,
                     interests: list[ResearchInterest]) -> RecommendationAssessment:
        """Checkpoint a model response so publication retries do not reassess.

        Args:
            candidate: Bibliographic metadata.
            evidence: Material actually retrieved.
            interests: Read-only human priorities.

        Returns:
            Evidence-grounded decision with separate epistemic layers.
        """
        assessor = self.services.fixture_recommender if self.demo or candidate.demo else self.services.recommender
        self.logger.info(
            'Assessing candidate: title=%r mode=%s.',
            candidate.title, 'fixed demo assessment' if self.demo or candidate.demo else 'configured model',
            extra={"details": {'candidate': candidate.id}},
        )
        assessment = await assessor.assess(candidate, evidence, interests)
        self.logger.info(
            'Assessment completed: title=%r qualified=%s category=%s.',
            candidate.title, assessment.qualified,
            assessment.category,
            extra={"details": {'candidate': candidate.id}},
        )
        return assessment

    @DBOS.step(name="ResearchWorkflows.find_duplicate")
    @trace_call("step", "find_duplicate")
    def find_duplicate(self, candidate: PaperCandidate) -> str | None:
        """Check local publication state and targeted historical feed identities.

        Args:
            candidate: Candidate to test before evidence and model expense.

        Returns:
            Existing destination identity or None.
        """
        identity = candidate_identity(candidate)
        url_identity = candidate_identity(candidate.model_copy(update={"doi": ""})) if candidate.doi else identity
        for source in dict.fromkeys((identity, url_identity)):
            previous = self.index.get(f"recommendation:{source}")
            if previous is not None:
                self.logger.info(
                    'Previously published candidate found in local index.',
                    extra={"details": {'candidate': candidate.id}},
                )
                return previous["page_id"]
        if self.index.focused_seen(paper_keys(candidate)):
            return "Previously published in Focused Research Feed"
        url = self.services.feed.find_existing(candidate)
        self.logger.info(
            'Historical Feed lookup completed: duplicate=%s.',
            url is not None,
            extra={"details": {'candidate': candidate.id}},
        )
        return url

    @DBOS.step(name="ResearchWorkflows.prepare_article")
    @trace_call("step", "prepare_article")
    async def prepare_article(self, recommendation: Recommendation) -> PaperEvidence:
        """Reuse substantive writing notes or attempt one expansion of limited or legacy evidence."""
        original = recommendation.evidence
        candidate = recommendation.candidate
        if (getattr(original, "writing_read", None) == "initial"
                and original.primary_source and original.text.strip()
                and is_primary_evidence_url(original.source_url)
                and has_substantive_evidence(original) and original.summary.strip()):
            self.logger.info("Reusing assessed primary reading for writing: title=%r.", candidate.title)
            return original.model_copy(update={"writing_read": "reused"})

        self.logger.info("Expanding limited or legacy reading for writing: title=%r.", candidate.title)
        fallback = original.model_copy(update={"writing_read": "fallback"})
        try:
            evidence = await self.services.evidence.read(candidate, for_writing=True)
        except Exception as error:
            fallback.limitations = [*original.limitations, f"扩展阅读失败（{type(error).__name__}）。"]
            return fallback
        if not evidence.primary_source or not evidence.text.strip() or not is_primary_evidence_url(evidence.source_url):
            fallback.limitations = [*original.limitations, evidence.failure or "扩展阅读未能取得可读的一手材料。"]
            return fallback
        if original.full_text and not evidence.full_text:
            return fallback
        if getattr(original, "evidence_depth", None) == "substantive" and not (
            evidence.full_text or getattr(evidence, "evidence_depth", None) == "substantive"
        ):
            return fallback
        if recommendation.assessment.category == "Exceptional Event" and evidence.source_url != original.source_url:
            return fallback
        return evidence.model_copy(update={
            "writing_read": "expanded",
            "resolved_source": getattr(original, "resolved_source", None) or getattr(evidence, "resolved_source", None),
        })

    @DBOS.step(name="ResearchWorkflows.write_feed")
    @trace_call("step", "write_feed")
    async def write_feed(self, recommendation: Recommendation):
        from assistant.components.execution.writer.models import WritingRequest
        assessment = recommendation.assessment
        requirements = (
            "默认以简体中文撰写正文、摘要和图注，保留原题和技术术语。\n\n"
            f"{COLUMN_PURPOSES[assessment.category]}\n\n{assessment.reason}"
        )
        if question := getattr(assessment, "research_question", ""):
            requirements += f"\n\n请回答以下研究问题。\n{question}"
        request = WritingRequest(
            title=recommendation.candidate.title, format="feed",
            requirements=requirements,
            materials=recommendation.model_dump(exclude={"manuscript": True, "evidence": {"process"}}),
            full_text_verified=recommendation.evidence.full_text,
        )
        try:
            return await self.services.writer.write(request)
        except ChatGPTAuthError:
            raise
        except Exception as error:
            return f"{type(error).__name__}: {error}"

    @DBOS.step(name="ResearchWorkflows.publish")
    @trace_call("step", "publish")
    async def publish(self, recommendation: Recommendation, day: str,
                      report: RecommendationRun) -> EditionItem | str:
        """Publish with a stable key and save the mapping only after readback.

        Args:
            recommendation: Real source passing all evidence and quota gates.
            day: Current recommendation day for a failure report.
            report: Current progress to preserve when publication fails.

        Returns:
            Verified Feed item, or a legacy URL.
        """
        identity = candidate_identity(recommendation.candidate)
        key = hashlib.sha256(f"research-feed:{identity}".encode()).hexdigest()
        self.logger.info(
            'Publishing real recommendation: title=%r category=%s.',
            recommendation.candidate.title, recommendation.assessment.category,
            extra={"details": {'candidate': recommendation.candidate.id}},
        )
        try:
            receipt = self.services.publisher.publish_recommendation(recommendation, key)
            url = receipt if isinstance(receipt, str) else receipt.url
        except Exception as error:
            detail = report_text(visual_details(recommendation.manuscript, f"{type(error).__name__}: {error}"))
            self.logger.exception(
                'Recommendation publication failed; preserving recovery report. %s', detail,
                extra={"details": {'candidate': recommendation.candidate.id, 'workflow': DBOS.workflow_id}},
            )
            report.pending_recovery[recommendation.candidate.id] = detail
            # Record failure inside the incomplete step: replay keeps the same step order.
            await self._record_report(day, report)
            raise
        self.index.save(f"recommendation:{identity}", key, DBOS.workflow_id, url, "Published")
        self.index.record_recommendation(identity, recommendation.candidate.breadth, day)
        self.index.record_coverage(identity, recommendation.candidate.breadth,
                                   recommendation.candidate.published_date, day)
        self.logger.info(
            'Recommendation publication verified.',
            extra={"details": {'candidate': recommendation.candidate.id, 'url': report_text(url)}},
        )
        return receipt

    def _edition_targets(self, report: RecommendationRun) -> dict:
        """Distinguish configured limits from the soft daily aim and explain any shortfall."""
        target = self.settings.minimum_count
        budget = self.settings.reading_budget
        shortfall = ""
        if not report.demo and len(report.published) < target:
            if report.pending_recovery:
                shortfall = "仍有条目待恢复。"
            elif all(len(report.columns[column].published) >= self.maxima[column] for column in CATEGORIES):
                shortfall = "各栏均已达到发布上限或停用。"
            elif report.reading_attempts >= budget:
                shortfall = f"已用完 {budget} 个候选的阅读额度。"
            else:
                shortfall = "可用候选中能通过审核并成稿的条目不足。"
        return {"target_count": target, "selection_limit": self.settings.selected_count,
                "reading_budget": budget, "shortfall_reason": shortfall}

    @DBOS.step(name="ResearchWorkflows.save_report")
    @trace_call("step", "save_report")
    async def save_report(self, day: str, report: RecommendationRun) -> dict:
        """Persist current report as a DBOS event and a readable local file.

        Args:
            day: Shanghai calendar day supplied by the caller.
            report: Current actual publication and exclusion outcomes.
        """
        await self._record_report(day, report)
        initial = getattr(report.discovery, "column_reports", {})
        refill = getattr(report.supplemental_discovery, "column_reports", {})
        return {
            "edition_columns": {
                column: {
                    **coverage.model_dump(),
                    "initial": initial[column].model_dump() if column in initial else None,
                    "refill": refill[column].model_dump() if column in refill else None,
                }
                for column, coverage in report.columns.items()
            },
            "selected_count": len(report.selected),
            "published_count": len(report.published),
            "pending_count": len(report.pending_recovery),
            **self._edition_targets(report),
            "reading_attempts": report.reading_attempts,
            "active_topics": self._active_topics(report),
            "source_failures": report.source_failures,
            "demo": report.demo,
        }

    async def _record_report(self, day: str, report: RecommendationRun, *, record_event: bool = True) -> None:
        """Write a report from a checkpoint or incomplete publication step.

        Args:
            day: Intended Shanghai date.
            report: Latest selection and publication state.
            record_event: Record a DBOS event inside a step; workflow-level failure
                reports write only the file so retry does not shift step numbers.
        """
        data = report_data(report.model_dump(mode="json"))
        data.update(self._edition_targets(report))
        if record_event:
            await DBOS.set_event_async("report", data)
        reports = self.directory / "recommendations"
        reports.mkdir(parents=True, exist_ok=True)
        # The digest avoids trusting date/job strings as arbitrary file paths.
        identity = hashlib.sha256(DBOS.workflow_id.encode()).hexdigest()
        path = reports / f"{identity}.json"
        payload = {"day": day, "workflow_id": DBOS.workflow_id, **data,
                   "publication_count": len(report.published), "short_term_interest_changes": []}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.logger.info(
            'Recommendation report saved: published=%d rejected=%d source_failures=%d pending_recovery=%d.',
            len(report.published),
            len(report.rejected),
            len(report.source_failures),
            len(report.pending_recovery),
            extra={"details": {'path': path}},
        )


    # Persisted feedback workflows retain their registration while their business
    # implementation lives beside the review process that invokes them.
