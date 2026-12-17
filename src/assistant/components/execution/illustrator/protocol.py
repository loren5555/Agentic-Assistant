"""Illustrate a single commission in its full writing context."""
from typing import TYPE_CHECKING, Protocol

from .models import Illustration, IllustrationRequest

if TYPE_CHECKING:
    from assistant.components.execution.writer.models import Manuscript, WritingRequest


class IllustratorProtocol(Protocol):
    async def illustrate(
        self, request: "WritingRequest", manuscript: "Manuscript", illustration: IllustrationRequest,
    ) -> Illustration:
        """Return an individually checked, standalone interactive figure."""
        ...
