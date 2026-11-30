"""Author a platform-independent manuscript from an explicit writing commission."""
from typing import Protocol
from .models import Manuscript, WritingRequest


class WriterProtocol(Protocol):
    async def write(self, request: WritingRequest) -> Manuscript:
        """Return Markdown, summary and evidence scope for review or publication."""
        ...
