"""Read prior research independently of the human project maintenance workflow."""

from typing import Protocol

from pydantic import BaseModel


class ResearchContext(BaseModel):
    """A bounded private excerpt with an address the researcher can revisit."""

    title: str
    url: str
    goal: str
    text: str
    status: str
    truncated: bool


class ResearchContextProtocol(Protocol):
    """Expose research history without granting agents any write capability."""

    def search(self, query: str, *, limit: int = 3) -> list[ResearchContext]:
        """Find related work, or return current priorities for an empty query."""
        ...
