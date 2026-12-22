"""Describe the display and catalog metadata requested from Pool Editor."""

from typing import Protocol

from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.recommendations.recommender.models import PoolTranslations


class PoolEditorProtocol(Protocol):
    """Prepare display metadata without judging or publishing a candidate."""

    async def translate_pool(
        self, candidates: list[PaperCandidate], catalog: list[dict] | None = None,
    ) -> PoolTranslations:
        """Return Chinese display text and suggested tags for each supplied ID."""
        ...
