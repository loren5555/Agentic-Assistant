"""Editorial ranking and assessment interface.

Input origin:
    Discovery Pool metadata and accessible evidence.
Output destination:
    Rankings and grounded judgments return to the newspaper workflow.
Responsibility:
    Judge selection without modifying source records or human preferences.
"""

from typing import Protocol
from assistant.components.recommendations.discovery.models import PaperCandidate, ResearchInterest
from assistant.components.recommendations.evidence_reader.models import PaperEvidence
from assistant.components.recommendations.focused import (
    FocusedAssessment, FocusedIdeaAssessment, FocusedIdeaContext, FocusedSearchPlan,
)
from assistant.components.recommendations.recommender.models import RecommendationAssessment, PoolTranslations


class RecommenderProtocol(Protocol):
    """Assess evidence without publishing or modifying interests."""

    async def translate_pool(self, candidates: list[PaperCandidate], catalog: list[dict] | None = None) -> PoolTranslations:
        """Prepare Chinese display text while preserving original bibliographic data."""
        ...

    async def rank(self, candidates: list[PaperCandidate], interests: list[ResearchInterest]) -> list[str]:
        """Rank pool metadata before selective source reading."""
        ...

    async def assess_focused(
        self, question: str, candidate: PaperCandidate, evidence: PaperEvidence,
    ) -> FocusedAssessment:
        """Judge whether a source can advance one explicitly watched question."""
        ...

    async def plan_focused_search(self, context: FocusedIdeaContext) -> FocusedSearchPlan:
        """Suggest public search phrases from an Idea's research record."""
        ...

    async def assess_focused_idea(
        self, context: FocusedIdeaContext, candidate: PaperCandidate, evidence: PaperEvidence,
    ) -> FocusedIdeaAssessment:
        """Judge how primary evidence relates to the Idea's research record."""
        ...

    async def assess(
        self, candidate: PaperCandidate, evidence: PaperEvidence,
        interests: list[ResearchInterest],
    ) -> RecommendationAssessment:
        """Judge source quality and relevance.

        Args:
            candidate: Source metadata.
            evidence: Retrieved primary material.
            interests: Current research priorities.

        Returns:
            Grounded assessment, including explicit rejection when appropriate.
        """
        ...
