"""Daily paper leads linked to watched Ideas and their research records."""

from typing import Literal

from pydantic import BaseModel, Field

from assistant.components.execution.writer.models import Manuscript
from assistant.runtime.records import digest


MAX_FOCUSED_TOPICS = 2
MAX_FOCUSED_PAPERS = 8  # Allow the largest target (7) to finish a two-candidate round.
MAX_FOCUSED_QUERIES = 3
MAX_QUERY_TERMS = 3


class FocusedIdea(BaseModel):
    title: str
    url: str
    page_id: str | None = None


class FocusedTopic(BaseModel):
    """Historical shape retained for saved DBOS topic checkpoints."""

    idea: FocusedIdea
    public_topic: str
    question: str


class FocusedIdeaContext(BaseModel):
    idea: FocusedIdea
    notes: str = ""
    research_fields: dict[str, str] = Field(default_factory=dict)
    public_topic: str = ""

    def research_record(self) -> dict[str, str | dict[str, str]]:
        """Expose the Idea text to the local recommender without a Notion identity."""
        return {"title": self.idea.title[:300], "notes": self.notes, "research_fields": self.research_fields}


class FocusedSearchGroup(BaseModel):
    terms: list[str] = Field(min_length=1, max_length=MAX_QUERY_TERMS)


class FocusedSearchPlan(BaseModel):
    """Model output before the public-search boundary validates each group."""

    groups: list[FocusedSearchGroup] = Field(max_length=MAX_FOCUSED_QUERIES)


class FocusedAssessment(BaseModel):
    """A reason supported by a short excerpt from the supplied primary text."""

    reason: str = Field(max_length=200)
    source_excerpt: str = Field(max_length=260)


class FocusedIdeaAssessment(FocusedAssessment):
    idea_excerpt: str = Field(max_length=200)


class FocusedPaper(BaseModel):
    """Keep the edition lightweight and attach artwork only at publication time."""

    title: str
    url: str
    idea: FocusedIdea
    reason: str
    search_source: Literal["aminer", "arxiv", "codex", "web", "pool"]
    keys: set[str] = Field(default_factory=set, exclude=True)
    article_id: str = Field(default="", exclude_if=lambda value: not value)
    manuscript: Manuscript | None = Field(default=None, exclude=True, repr=False)

    @property
    def stable_id(self) -> str:
        """Reuse the existing Notion identity across publication retries."""
        return digest(f"focused-research-feed:{self.url}")


class FocusedEdition(BaseModel):
    day: str
    mode: Literal["light", "deep"] | None = None
    status: Literal["ready", "no_topics", "no_matches", "unavailable"]
    # New editions use an empty list after a completed read with no eligible Ideas.
    ideas: list[FocusedIdea] | None = None
    papers: list[FocusedPaper] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
