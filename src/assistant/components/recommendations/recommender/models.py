"""Newspaper assessment and edition products.

Input origin:
    Discovery metadata, reading evidence and preference context.
Output destination:
    Ranked candidates, selection judgments and edition reports return to workflows.
Responsibility:
    Separate editorial conclusions, publication outcomes and optional source failures.
"""

from assistant.components.recommendations.discovery.models import DiscoveryResult, PaperCandidate
from assistant.components.recommendations.evidence_reader.models import PaperEvidence
from assistant.components.recommendations.categories import CATEGORIES as CATEGORIES
from assistant.components.recommendations.categories import RecommendationCategory as RecommendationCategory
from assistant.components.execution.writer.models import Manuscript
from assistant.components.recommendations.tags import DirectionTag
from pydantic import BaseModel, Field
from assistant.runtime.records import ExecutionProcess


class RecommendationAssessment(BaseModel):
    """Explain a recommendation with separate epistemic layers.

    Attributes:
        qualified: Whether the evidence and relevance justify publication.
        category: Destination category, or None when rejected.
        reason: Grounded relevance or rejection explanation.
        author_claims: Claims attributed to the source authors.
        experimental_support: Experiments actually described in the evidence.
        agent_inference: Agent interpretation, clearly distinct from evidence.
        research_question: Current question that the Mainline evidence addresses.
        official_source_url: Original record that substantiates an Exceptional Event.
    """

    qualified: bool
    category: RecommendationCategory | None
    reason: str
    author_claims: list[str]
    experimental_support: list[str]
    agent_inference: list[str]
    credibility: str = ""
    novelty: str = ""
    concerns: list[str] = Field(default_factory=list)
    review_consensus: str = ""
    author_response: str = ""
    unresolved_review_issues: list[str] = Field(default_factory=list)
    research_question: str = ""
    official_source_url: str = ""


class Recommendation(BaseModel):
    """Bundle a candidate with its accessible evidence and assessment."""

    candidate: PaperCandidate
    evidence: PaperEvidence
    assessment: RecommendationAssessment
    day: str = ""
    manuscript: Manuscript | None = None


class EditionItem(BaseModel):
    """Keep a titled editorial outcome with its supporting source or Feed URL."""

    title: str
    url: str = ""
    detail: str = ""


def visual_details(manuscript: Manuscript, outcome: str) -> str:
    """Distinguish the Writer's selection from the cover actually found by Publisher."""
    visuals = getattr(manuscript, "feed_visuals", None)
    if visuals is None:
        figures = getattr(manuscript, "illustrations", [])
        body = "、".join(f.id for f in figures) or "未记录"
        return f"{outcome}。正文插图 · {body}。稿件未记录选图说明和制图次数。"
    names = {"original": "原文图", "static": "自制静态图", "interactive": "自制交互图预览"}
    source = names.get(visuals.cover_source, "未选定")
    if visuals.cover_url:
        source += f" {visuals.cover_url}"
    elif visuals.cover_id:
        source += f"（复用正文图 {visuals.cover_id}）"
    elif visuals.cover_png:
        source += "（独立封面）"
    body = "； ".join(visuals.body_figures) or "无"
    lines = [outcome, f"封面候选 · {source}", visuals.reason, f"正文插图 · {body}",
             f"制图调用 {visuals.illustration_calls} 次，失败 {len(visuals.illustration_failures)} 次",
             *visuals.illustration_failures, *visuals.warnings]
    return "。 ".join(line.rstrip("。") for line in lines if line) + "。"


class ColumnEditionReport(BaseModel):
    """Track editorial coverage independently of discovery provenance."""

    rejected: list[EditionItem] = Field(default_factory=list)
    qualified: list[EditionItem] = Field(default_factory=list)
    published: list[EditionItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class RecommendationRun(BaseModel):
    """Report selection separately from actual verified publication.

    Attributes:
        demo: Whether discovery is a fixture rather than a real search.
        discovery: Search candidates, coverage notes and invocation telemetry.
        evidence: Reading results, including rejected or unavailable candidates.
        failed_processes: CLI traces retained for failed provider invocations.
        selected: Candidates passing gates and daily maxima.
        rejected: Candidate identities and exclusion reasons.
        source_failures: Retrieval failures.
        published: Verified URLs, empty for demo runs.
        pending_recovery: Failed writes still awaiting retry.
        supplemental_discovery: The single targeted refill, when requested.
        columns: Coverage and publishing outcomes for each editorial column.
        reading_attempts: Candidates read against the configured limit.
    """

    demo: bool = False
    pool_count: int = 0
    discovery: DiscoveryResult | None = None
    evidence: dict[str, PaperEvidence] = Field(default_factory=dict)
    failed_processes: dict[str, ExecutionProcess] = Field(default_factory=dict)
    selected: list[Recommendation] = Field(default_factory=list)
    rejected: dict[str, str] = Field(default_factory=dict)
    source_failures: dict[str, str] = Field(default_factory=dict)
    published: list[str] = Field(default_factory=list)
    pending_recovery: dict[str, str] = Field(default_factory=dict)
    supplemental_discovery: DiscoveryResult | None = None
    columns: dict[RecommendationCategory, ColumnEditionReport] = Field(default_factory=dict)
    reading_attempts: int = 0


class RankedCandidates(BaseModel):
    """Order pool source identities for selective reading; no publication yet."""

    ids: list[str]


class PoolTranslation(BaseModel):
    """Translate only display text while preserving bibliographic identity."""

    id: str
    display_title: str
    summary: str
    directions: list[DirectionTag] = Field(default_factory=list, max_length=3)
    topics: list[str]
    discovery_reason: str


class PoolTranslations(BaseModel):
    """Return a batch of Chinese quick-skim presentations."""

    items: list[PoolTranslation]
