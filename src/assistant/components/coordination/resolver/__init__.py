"""Assess a changed input against the current manuscript and authorized scope.

Workflows supply current source material, destination and retained work. Decisions
return to the workflow owning the next write. Only ambiguous changes need review.
"""

from datetime import datetime
from typing import Literal, Protocol
from pydantic import BaseModel


class VersionConflict(ValueError):
    """A live dependency changed before a business write."""


class DestinationUnavailable(VersionConflict):
    """The target has been removed or no longer belongs to the reviewed collection."""


class TargetChanged(VersionConflict):
    """Writer must read the destination again before replacing its content."""


class Resolution(BaseModel):
    action: Literal["revise_manuscript", "new_proposal", "ask"]
    reason: str


class ResolverProtocol(Protocol):
    async def decide(self, source, manuscript) -> Resolution:
        """Choose the next owner for an existing manuscript under current requirements."""
        ...


def source_is_current(owner, source, version=None):
    if version is None:
        processor = owner.services.processor(source.kind)
        read_version = getattr(processor, "read_version", None)
        version = read_version(source) if read_version else processor.read(source).page_version_ref
    if version == source.page_version_ref:
        return True
    if version.page_name != source.title or version.page_version != source.version:
        return False
    if owner.index.acknowledged_pair(source.page_version_ref.identifier, version.identifier):
        return True
    # Historical Notion acknowledgements used the raw millisecond UTC timestamp.
    try:
        stamp = datetime.fromisoformat(version.last_modified_time).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except ValueError:
        stamp = version.last_modified_time
    current = source.model_copy(update={"revision": stamp})
    return owner.index.acknowledged_pair(source.intake_snapshot, current.intake_snapshot)
