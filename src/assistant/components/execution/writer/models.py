"""The publishable manuscript returned to a workflow, separate from its assignment."""
from typing import Literal
from pydantic.json_schema import SkipJsonSchema
from assistant.components.execution.illustrator.models import MAX_ILLUSTRATIONS, Illustration, IllustrationRequest
from pydantic import BaseModel, Field, StrictBool
from assistant.components.execution.briefer.models import PaperReadingMetadata


class Draft(BaseModel):
    """Supply the body, catalog summary and evidence scope used by Publisher."""

    content: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    evidence_level: Literal["full_text", "abstract", "notes", "metadata"]
    reading: PaperReadingMetadata | None = None
    ready_to_publish: bool = True
    missing_material: str = ""
    illustration_requests: list[IllustrationRequest] = Field(
        default_factory=list, max_length=MAX_ILLUSTRATIONS, exclude_if=lambda v: not v,
    )


class FeedVisuals(BaseModel):
    """Describe the verified cover, published body figures and tool outcomes.

    Attributes:
        cover_id: Reuse this body illustration's preview when present.
        cover_png: Base64 PNG for an original figure or a standalone cover.
    """

    cover_png: str = ""
    cover_id: str = ""
    cover_source: Literal["original", "static", "interactive", ""] = ""
    cover_url: str = ""
    reason: str = ""
    body_figures: list[str] = Field(default_factory=list)
    illustration_calls: int = 0
    illustration_failures: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        """Check the cover separately from the count of distinct body figures."""
        return bool(self.cover_source) and len(self.body_figures) >= 2

    def report_shortfall(self, reason: str) -> None:
        """Keep a concrete artwork gap visible at the start of the publication report."""
        if not self.complete:
            cover = "已选封面" if self.cover_source else "缺少封面"
            count = len(self.body_figures)
            body = f"正文有 {count} 幅不同的图" if count >= 2 else f"正文有 {count} 幅图，至少需要 2 幅不同的图"
            self.warnings.insert(0, f"⚠ 配图未达标，{cover}，{body}。{reason}")


class Manuscript(Draft):
    """Attach verified illustrations after the Writer reviews the rendered result."""

    illustrations: SkipJsonSchema[list[Illustration]] = Field(default_factory=list, exclude_if=lambda v: not v)
    feed_visuals: SkipJsonSchema[FeedVisuals | None] = Field(default=None, exclude_if=lambda v: v is None)


class WritingRequest(BaseModel):
    """Supply a platform-independent commission and the evidence needed to write it.

    Attributes:
        allow_web_search: False limits writing to supplied material. Reports require
            explicit permission. Provider settings can disable all public checks.
        figure_sources: Explicit arXiv URLs authorized for figure lookup only,
            including when general web search is disabled for this commission.
    """

    title: str
    format: Literal["paper", "knowledge", "report", "proposal", "feed", "spark", "idea", "research_interest"]
    requirements: str
    human_instruction: str = ""
    materials: dict = Field(default_factory=dict)
    existing_manuscript: str = ""
    full_text_verified: bool = False
    allow_web_search: StrictBool | None = None
    figure_sources: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)

    @property
    def web_search_allowed(self) -> bool:
        """Apply the commission's permission within its document format's limits."""
        if self.format in {"paper", "knowledge", "feed"}:
            return self.allow_web_search is not False
        return self.format == "report" and self.allow_web_search is True
