"""Contracts shared by exploration and tracking at both intensities."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from assistant.components.recommendations.categories import CATEGORIES, RecommendationCategory
from assistant.components.recommendations.discovery.models import (
    DiscoveryResult,
    PaperCandidate,
    ResearchInterest,
)

CollectionMode = Literal["deep", "light"]
CollectionPurpose = Literal["exploration", "tracking"]
AgeBucket = Literal[
    "week", "month", "quarter", "half_year", "year", "three_years", "older"
]


class SearchDirection(BaseModel):
    """A concrete reusable query allocated to a breadth and publication-age range."""

    model_config = ConfigDict(extra="forbid")
    query: str
    breadth: Literal["Core", "Broader", "Neighboring", "Cross-disciplinary"]
    age: AgeBucket
    reason: str = ""


class CoverageCell(BaseModel):
    """Show actual publication count and target share for one distribution cell."""

    model_config = ConfigDict(extra="forbid")
    breadth: str
    age: AgeBucket
    target: float
    published: int = 0
    deficit: float = 0
    available: int = 0


class CollectionRequest(BaseModel):
    """Give collectors a bounded brief, not the entire history or private credentials."""

    model_config = ConfigDict(extra="forbid")
    day: str
    mode: CollectionMode
    purpose: CollectionPurpose = "exploration"
    interests: list[ResearchInterest]
    coverage: list[CoverageCell]
    pool: list[PaperCandidate] = Field(default_factory=list)
    directions: list[SearchDirection] = Field(default_factory=list)
    recent_queries: list[str] = Field(default_factory=list)
    recent_day: str = ""
    recent_counts: dict[RecommendationCategory, int] = Field(default_factory=dict)
    max_queries: int = Field(default_factory=lambda data: 20 if data.get("mode") == "deep" else 6)
    max_candidates: int = 40
    columns: list[RecommendationCategory] = Field(default_factory=lambda: list(CATEGORIES))
    targeted: bool = False
    active_topics: list[str] = Field(default_factory=list)
    # None identifies pre-context tracking checkpoints and ordinary exploration.
    research_context: dict[str, list[str]] | None = Field(default=None, repr=False)
    privacy_filter: str = Field(default="", repr=False)
    focus_note: str = ""
    frontier_days: int = 90


class CollectionResult(BaseModel):
    """Retain discoveries, reusable queries and source-level retrieval failures."""

    model_config = ConfigDict(extra="forbid")
    mode: CollectionMode
    purpose: CollectionPurpose = "exploration"
    discovery: DiscoveryResult
    directions: list[SearchDirection]
    failures: dict[str, str] = Field(default_factory=dict)
