"""The publishable manuscript returned to a workflow, separate from its assignment."""
from typing import Literal
from pydantic import BaseModel, Field
from assistant.components.execution.briefer.models import PaperReadingMetadata


class Manuscript(BaseModel):
    """Supply the body, catalog summary and evidence scope used by Publisher."""

    content: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    evidence_level: Literal["full_text", "abstract", "notes", "metadata"]
    reading: PaperReadingMetadata | None = None
    ready_to_publish: bool = True
    missing_material: str = ""


class WritingRequest(BaseModel):
    """Supply a platform-independent commission and the evidence needed to write it."""

    title: str
    format: Literal["paper", "knowledge", "report", "feed", "spark", "idea", "research_interest"]
    requirements: str
    human_instruction: str = ""
    materials: dict = Field(default_factory=dict)
    existing_manuscript: str = ""
    full_text_verified: bool = False
