"""Source extraction and feedback operations.

Input origin:
    Workflows request current source versions or verified acknowledgement.
Output destination:
    SourceMaterial and reopened versions return to Organizer and Proposer.
Responsibility:
    Own source access and queue state, independent of model decisions.
"""

from typing import Protocol
from assistant.components.data.sources.models import SourceMaterial, SourceHistory


class ContextContent(Protocol):
    """Expose meaningful source content independently of storage metadata."""

    @property
    def context_content(self) -> str:
        """Provide meaningful material for model context.

        Returns:
            Human-readable source content without storage metadata.
        """
        ...


class SourceProcessor(Protocol):
    """Read, acknowledge and reopen versions of one source collection."""

    def initialize_schema(self) -> None:
        """Prepare only assistant-owned properties."""
        ...

    def list_pending(self, page_id: str | None = None) -> list[SourceMaterial]:
        """Read eligible inputs.

        Args:
            page_id: Optional explicit source page.

        Returns:
            Source snapshots retaining evidence and human context.
        """
        ...

    def read_version(self, source: SourceMaterial):
        """Local providers can read their stored record without a remote body fetch."""
        return self.read(source).page_version_ref

    def read(self, source: SourceMaterial) -> SourceMaterial:
        """Refresh source scope.

        Args:
            source: Source identity to refresh.

        Returns:
            Current source snapshot.
        """
        ...

    def acknowledge(self, source: SourceMaterial) -> str | None:
        """Confirm successful proposal intake and return the resulting revision if available.

        Args:
            source: Unchanged source version whose proposal was published.
        """
        ...

    def apply_feedback(self, source: SourceMaterial, feedback: SourceHistory) -> SourceMaterial:
        """Replace the effective task once and reopen the original source.

        Args:
            source: Original work scope.
            feedback: Prepared current task and stable feedback receipt.

        Returns:
            New or previously updated source version.
        """
        ...
