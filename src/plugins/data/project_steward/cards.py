"""Project supported review findings onto the two research Gallery fields."""

from hashlib import sha256
import re

from assistant.components.coordination.project_steward.models import ProjectContribution
from plugins.data.sources.notion import plain_text

from .links import rich_text

PROGRESS = "研究进展"
NEXT = "下一步"
SNAPSHOT = "Steward Snapshot"
CARD_FIELDS = {name: "rich_text" for name in (PROGRESS, NEXT, SNAPSHOT)}


def _fingerprint(text: str) -> str:
    """Reserve an empty marker for fields the Steward has never written."""
    return sha256(text.encode()).hexdigest() if text else ""


def _plain(prop: dict) -> bool:
    """Treat links, mentions and manual formatting as human edits too."""
    for item in prop["rich_text"]:
        if item["type"] != "text" or item.get("href") or item["text"].get("link"):
            return False
        if any(value and value != "default" for value in item.get("annotations", {}).values()):
            return False
    return True


def card_updates(properties: dict, change: ProjectContribution) -> dict:
    """Refresh each unedited field independently and retain missing or personal values."""
    if (properties["Type"].get("select") or {}).get("name") != "Research":
        return {}
    if (properties["Status"].get("select") or {}).get("name") not in {"Active", "Planning"}:
        return {}
    if any(properties.get(name, {}).get("type") != kind for name, kind in CARD_FIELDS.items()):
        return {}
    stamp = plain_text(properties[SNAPSHOT])
    if not _plain(properties[SNAPSHOT]) or (stamp and not re.fullmatch(r"v1:(?:[a-f0-9]{64})?:(?:[a-f0-9]{64})?", stamp)):
        return {}
    previous = (stamp or "v1::").split(":")
    updates = {}
    for index, (name, value) in enumerate(((PROGRESS, change.progress or change.understanding),
                                           (NEXT, change.open_question)), start=1):
        current = plain_text(properties[name])
        if not value or not _plain(properties[name]) or _fingerprint(current) != previous[index]:
            continue
        # Keep the review entry intact in the page and bound the Gallery excerpt.
        summary = " ".join(value.split())
        if len(summary) > 120:
            summary = summary[:119].rstrip() + "…"
        if current != summary:
            updates[name] = {"rich_text": rich_text(summary)}
            previous[index] = _fingerprint(summary)
    if updates:
        updates[SNAPSHOT] = {"rich_text": rich_text(":".join(previous))}
    return updates
