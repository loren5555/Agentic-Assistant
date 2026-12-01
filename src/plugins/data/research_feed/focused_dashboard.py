"""Publish the saved focused paper edition in one dedicated Notion callout."""

from itertools import groupby
from logging import CRITICAL, getLogger

from notion_client.helpers import collect_paginated_api

from assistant.components.recommendations.focused import FocusedEdition
from plugins._shared.notion.client import Client
from plugins.data.sources.notion import plain_text, rich_text


HEADING = "你可能关心"
ICON = "🔎"
STATUS_TEXT = {
    "no_topics": "还没有可跟踪的问题。可在 Ideas 中为进行中的研究问题开启 Daily Paper Watch。",
    "no_matches": "这期没有找到值得推荐的新论文。",
    "unavailable": "这期未能完成论文推荐。",
}


class FocusedDashboardLayoutError(ValueError):
    """The configured page has no unique focused recommendations callout."""


class FocusedDashboardUpdateError(ValueError):
    """Notion returned a different edition from the one sent."""


def _linked_text(label: str, url: str) -> list[dict]:
    parts = rich_text(label)
    for part in parts:
        part["text"]["link"] = {"url": url}
    return parts


def _edition_text(edition: FocusedEdition) -> list[dict]:
    intro = f"{edition.day} · 上海日期"
    if edition.status in STATUS_TEXT:
        intro += f"\n{STATUS_TEXT[edition.status]}"
    elif edition.failures:
        intro += "\n部分推荐步骤遇到问题，本期结果可能不完整。"

    parts = rich_text(intro)
    for paper in edition.papers:
        parts.extend(rich_text("\n\n"))
        parts.extend(_linked_text(paper.title, paper.url))
        parts.extend(rich_text("\nIdea · "))
        parts.extend(_linked_text(paper.idea.title, paper.idea.url))
        parts.extend(rich_text(f"\n{paper.reason}"))
    return parts


def _text_and_links(parts: list[dict]) -> list[tuple[str | None, str]]:
    """Compare text and link spans even when Notion combines adjacent fragments."""
    return [
        (url, "".join(part.get("text", {}).get("content", part.get("plain_text", "")) for part in span))
        for url, span in groupby(parts, lambda part: (part.get("text", {}).get("link") or {}).get("url"))
    ]


class FocusedDashboard:
    def __init__(self, token: str, page_id: str) -> None:
        self.token = token
        self.page_id = page_id

    def publish(self, edition: FocusedEdition) -> None:
        """Replace the callout's text when the saved edition changes."""
        content = _edition_text(edition)
        expected = _text_and_links(content)
        # The SDK logs raw API error messages. The workflow reports a sanitized failure.
        with Client(auth=self.token, logger=getLogger(f"{__name__}.sdk"), log_level=CRITICAL) as client:
            blocks = collect_paginated_api(client.blocks.children.list, block_id=self.page_id, page_size=100)
            block = self._callout(blocks)
            if _text_and_links(block["callout"]["rich_text"]) == expected:
                return
            updated = client.blocks.update(block_id=block["id"], callout={"rich_text": content})
            if _text_and_links(updated.get("callout", {}).get("rich_text", [])) != expected:
                raise FocusedDashboardUpdateError("The updated callout differs from the saved focused edition")

    @staticmethod
    def _callout(blocks: list[dict]) -> dict:
        headings = [
            position for position, block in enumerate(blocks)
            if block["type"] == "heading_3" and plain_text(block["heading_3"]) == HEADING
        ]
        if len(headings) != 1 or headings[0] == len(blocks) - 1:
            raise FocusedDashboardLayoutError("Expected one top-level focused heading followed by its callout")
        block = blocks[headings[0] + 1]
        icon = (block.get("callout", {}).get("icon") or {})
        if block["type"] != "callout" or block.get("has_children") or icon.get("emoji") != ICON:
            raise FocusedDashboardLayoutError("Expected a dedicated 🔎 callout after the focused heading")
        return block
