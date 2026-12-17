"""Publish the saved focused paper edition in one dedicated Notion callout."""

from itertools import groupby
from logging import CRITICAL, getLogger
from time import sleep

from notion_client.helpers import collect_paginated_api

from assistant.components.recommendations.focused import FocusedEdition
from logger import get_logger
from plugins._shared.notion.client import Client
from plugins.data.sources.notion import plain_text, rich_text


HEADING = "你可能关心"
ICON = "🔎"
logger = get_logger("plugins.data.research_feed.focused_dashboard")
STATUS_TEXT = {
    "no_topics": (
        "本期没有符合条件的 Idea。可以在 Developing 或 Testing 等活跃状态的 Idea "
        "勾选 Daily Paper Watch，并补充研究记录。"
    ),
    "no_matches": "已完成本期检索，暂无符合推荐条件的新论文。",
    "unavailable": "本期论文推荐未能完成。",
}
FAILURE_LABELS = {
    "ideas": "读取 Idea 研究记录",
    "planning": "规划检索主题",
    "aminer": "检索 AMiner",
    "arxiv": "检索 arXiv",
    "evidence": "读取论文原文",
    "assessment": "评估论文",
    "workflow": "运行论文推荐",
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
    lines = [f"{edition.day} · 上海日期"]
    if edition.status in STATUS_TEXT:
        lines.append(STATUS_TEXT[edition.status])
    if edition.status == "ready" and edition.failures:
        lines.append("本期有推荐，部分步骤未完成。")
    stages = dict.fromkeys(FAILURE_LABELS[stage] for stage in edition.failures if stage in FAILURE_LABELS)
    if stages:
        lines.append(f"受影响的步骤 · {'、'.join(stages)}")
    if not edition.ideas and edition.status in {"ready", "no_matches"}:
        lines.append("历史记录未保存本期跟踪的 Idea。")

    parts = rich_text("\n".join(lines))
    if edition.ideas:
        parts.extend(rich_text("\n本期跟踪的 Idea · "))
        for index, idea in enumerate(edition.ideas):
            if index:
                parts.extend(rich_text("、"))
            parts.extend(_linked_text(idea.title, idea.url))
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
            if _text_and_links(updated.get("callout", {}).get("rich_text", [])) == expected:
                return
            # A successful update can return an older snapshot. Re-read only this block,
            # never repeat a write or weaken the comparison of the linked spans.
            for delay in (0.5, 1.5):
                sleep(delay)
                saved = client.blocks.retrieve(block_id=block["id"])
                actual = _text_and_links(saved.get("callout", {}).get("rich_text", []))
                if actual == expected:
                    logger.info("Focused Dashboard verified on readback: day=%s.", edition.day)
                    return
            logger.warning("Focused Dashboard readback mismatch: day=%s expected_spans=%d actual_spans=%d text_equal=%s.",
                           edition.day, len(expected), len(actual),
                           "".join(text for _, text in actual) == "".join(text for _, text in expected))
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
