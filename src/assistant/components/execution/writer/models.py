"""The publishable manuscript returned to a workflow, separate from its assignment."""
from typing import Literal
from pydantic.json_schema import SkipJsonSchema
from assistant.components.execution.illustrator.models import Illustration, IllustrationRequest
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
    illustration_requests: list[IllustrationRequest] = Field(default_factory=list, max_length=2, exclude_if=lambda v: not v)


class Manuscript(Draft):
    """Attach verified illustrations after the Writer reviews the rendered result."""

    illustrations: SkipJsonSchema[list[Illustration]] = Field(default_factory=list, exclude_if=lambda v: not v)


class WritingRequest(BaseModel):
    """Supply a platform-independent commission and the evidence needed to write it.

    Attributes:
        allow_web_search: False limits writing to supplied material. Reports require
            explicit permission. Provider settings can disable all public checks.
    """

    title: str
    format: Literal["paper", "knowledge", "report", "proposal", "feed", "spark", "idea", "research_interest"]
    requirements: str
    human_instruction: str = ""
    materials: dict = Field(default_factory=dict)
    existing_manuscript: str = ""
    full_text_verified: bool = False
    allow_web_search: StrictBool | None = None

    @property
    def web_search_allowed(self) -> bool:
        """Apply the commission's permission within its document format's limits."""
        if self.format in {"paper", "knowledge", "feed"}:
            return self.allow_web_search is not False
        return self.format == "report" and self.allow_web_search is True
