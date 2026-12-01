"""Daily paper leads linked to explicitly watched research questions."""

from typing import Literal

from pydantic import BaseModel, Field


MAX_FOCUSED_TOPICS = 2
MAX_FOCUSED_PAPERS = 3


class FocusedIdea(BaseModel):
    title: str
    url: str
    page_id: str | None = None


class FocusedTopic(BaseModel):
    idea: FocusedIdea
    public_topic: str
    question: str


class FocusedAssessment(BaseModel):
    """A reason supported by a short excerpt from the supplied primary text."""

    reason: str = Field(max_length=200)
    source_excerpt: str = Field(max_length=260)


class FocusedPaper(BaseModel):
    title: str
    url: str
    idea: FocusedIdea
    reason: str
    search_source: Literal["aminer", "arxiv"]
    keys: set[str] = Field(default_factory=set, exclude=True)


class FocusedEdition(BaseModel):
    day: str
    status: Literal["ready", "no_topics", "no_matches", "unavailable"]
    ideas: list[FocusedIdea] = Field(default_factory=list)
    papers: list[FocusedPaper] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
