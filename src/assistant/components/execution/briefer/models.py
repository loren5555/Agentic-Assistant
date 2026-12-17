"""Reading material and grounded briefs.

Input origin:
    Approved reading tasks provide source text, bibliographic context and evidence scope.
Output destination:
    Briefer returns reading products; Publisher consumes their reading metadata.
Responsibility:
    Keep source identity and actual reading coverage distinct from generated summaries.
"""

from typing import Literal
from pydantic.json_schema import SkipJsonSchema
from assistant.components.execution.illustrator.models import Illustration
from assistant.components.recommendations.tags import DirectionTag
from pydantic import BaseModel, Field


ReadingSourceKind = Literal["notero", "simpread", "inbox"]


class ReadingMaterial(BaseModel):
    """Preserve the material actually available for reading.

    Attributes:
        kind: Raw input collection, not an organized output database.
        page_id: Original Notion page identity.
        url: Original capture link.
        title: Source title.
        text: Captured content, notes, and metadata; not necessarily full text.
        metadata: Source metadata without timestamps or agent bookkeeping.
        revision: Current storage edit timestamp for diagnostics.
        full_text_verified: Whether acquisition independently verified original text.
        archive_requirements: Reader purpose, organization and coverage chosen for direct archival.
        human_instruction: Source supplement or current Workbench reviewer instruction.
        approved_proposal: Reviewed scope and concrete plan when dispatched from Workbench.
    """

    kind: ReadingSourceKind
    page_id: str
    url: str
    title: str
    text: str
    metadata: dict = Field(default_factory=dict)
    revision: str = ""
    version: int | None = None
    full_text_verified: bool = False
    archive_requirements: str = ""
    human_instruction: str = ""
    approved_proposal: dict = Field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """Identify the page revision used for this reading."""
        from assistant.components.data.version import PageVersion
        return PageVersion(page_id=self.page_id, page_name=self.title, last_modified_time=self.revision,
                           page_version=getattr(self, "version", None)).identifier

    @property
    def identity(self) -> str:
        """Prefer bibliographic identity over a storage-specific page identifier.

        Returns:
            Zotero URI, normalized DOI, or original capture page identity.
        """
        for name, value in self.metadata.items():
            if (
                "zotero" in name.lower() and "uri" in name.lower()
                and isinstance(value, str) and value
            ):
                return value
        for name, value in self.metadata.items():
            if name.lower() == "doi" and isinstance(value, str) and value:
                return "doi:" + value.lower().removeprefix("https://doi.org/")
        identity = f"{self.kind}:{self.page_id}"
        return identity


class ReadingBatch(BaseModel):
    """Return a bounded input page and the next source cursor.

    Attributes:
        captures: Source materials read during this query.
        next_cursor: Continuation token, or None at the end of the collection.
    """

    captures: list[ReadingMaterial]
    next_cursor: str | None = None


class PaperReadingMetadata(BaseModel):
    """Describe reading fields supported by the supplied paper material.

    Attributes:
        abstract: Original abstract, only when actually supplied.
        summary: Concise reading summary at the available evidence level.
        publication_date: Source publication date, preserving partial dates.
        publication: Journal, conference, or repository explicitly named by the source.
        keywords: Research topics and methods useful for browsing.
        tags: Broad research areas for organizing the reading library.
        code_url: Explicitly supplied official code link, or empty when unknown.
    """

    abstract: str = ""
    summary: str = ""
    publication_date: str = ""
    publication: str = ""
    keywords: list[str] = Field(default_factory=list)
    directions: list[DirectionTag] | None = None
    tags: list[str] = Field(default_factory=list)
    paper_url: str = Field(default="", exclude_if=lambda value: not value,
                           description="Primary URL for this specific paper (prefer its DOI or arXiv link), when supplied by the evidence.")
    code_url: str = ""


class ReadingBrief(BaseModel):
    """Describe a grounded organized output or the need for human-approved work.

    Attributes:
        destination: Paper, reusable knowledge, or a proposal requiring review.
        title: Organized output title.
        content: Brief with claims, evidence, limitations, and source links.
        evidence_level: Material actually read, not the apparent file type.
        reason: Classification explanation or proposed investigation rationale.
        reading: Structured paper reading fields, separate from citation management.
    """

    destination: Literal["papers", "knowledge", "proposal"]
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)
    illustrations: SkipJsonSchema[list[Illustration]] = Field(default_factory=list, exclude_if=lambda v: not v)
    evidence_level: Literal["full_text", "abstract", "notes", "metadata"]
    reason: str = Field(min_length=1)
    reading: PaperReadingMetadata = Field(default_factory=PaperReadingMetadata)
