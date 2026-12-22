"""Summarize this edition above the native Focused Research Feed."""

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
# The API may expose a linked view as an untitled child database.
INLINE_TITLES = {"Focused Research Feed", "View of Focused Research Feed", "Untitled"}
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
    "planning": "确定追踪范围",
    "collector": "采集主线候选",
    "ranking": "排列主线候选",
    "pool": "读取或更新发现池",
    "aminer": "检索论文",
    "arxiv": "检索论文",
    "evidence": "读取论文原文",
    "assessment": "评估论文",
    "writing": "撰写推荐",
    "workflow": "运行论文推荐",
}


class FocusedDashboardLayoutError(ValueError):
    """The focused section has no unambiguous summary or inline feed layout."""


class FocusedDashboardUpdateError(ValueError):
    """Notion returned a different edition from the one sent."""


def _edition_text(edition: FocusedEdition) -> list[dict]:
    """Report selection and reading issues without duplicating the linked Feed."""
    parts = [edition.day]
    if edition.ideas:
        parts.append(f"跟踪 {len(edition.ideas)} 个 Idea")
    if edition.status == "ready":
        articles = sum(bool(paper.article_id) for paper in edition.papers)
        if articles:
            parts.append(f"本期选出 {articles} 篇")
        if leads := len(edition.papers) - articles:
            parts.append(f"历史线索 {leads} 条，未保存正文")
    else:
        parts.append(STATUS_TEXT[edition.status])
    stages = dict.fromkeys(FAILURE_LABELS[stage] for stage in edition.failures if stage in FAILURE_LABELS)
    if stages:
        parts.append(f"部分步骤未完成（{'、'.join(stages)}）")
    return rich_text(" · ".join(parts))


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

    def publish(self, edition: FocusedEdition) -> str | None:
        """Replace the callout's text when the saved edition changes."""
        content = _edition_text(edition)
        expected = _text_and_links(content)
        # The SDK logs raw API error messages. The workflow reports a sanitized failure.
        with Client(auth=self.token, logger=getLogger(f"{__name__}.sdk"), log_level=CRITICAL) as client:
            blocks = collect_paginated_api(client.blocks.children.list, block_id=self.page_id, page_size=100)
            block = self._callout(blocks)
            if block is None:
                logger.info("Focused Dashboard Gallery mode: inline database follows the heading, "
                            "skipping the optional summary for day=%s.", edition.day)
                return "inline_feed"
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
    def _callout(blocks: list[dict]) -> dict | None:
        headings = [
            position for position, block in enumerate(blocks)
            if block["type"] == "heading_3" and plain_text(block["heading_3"]) == HEADING
        ]
        if len(headings) != 1 or headings[0] == len(blocks) - 1:
            raise FocusedDashboardLayoutError("Expected one focused heading followed by a summary or inline feed")
        block = blocks[headings[0] + 1]
        for other in blocks[headings[0] + 2:]:
            if other["type"] in {"heading_1", "heading_2", "heading_3"}:
                break
            if (other.get("callout", {}).get("icon") or {}).get("emoji") == ICON:
                raise FocusedDashboardLayoutError("Duplicate or misplaced focused summary")
            if block["type"] == "child_database" and other["type"] == "child_database":
                raise FocusedDashboardLayoutError("Multiple inline databases in the focused section")
        if block["type"] == "child_database" and block.get("child_database", {}).get("title") in INLINE_TITLES:
            return None
        icon = (block.get("callout", {}).get("icon") or {})
        if block["type"] != "callout" or block.get("has_children") or icon.get("emoji") != ICON:
            raise FocusedDashboardLayoutError("Expected a dedicated 🔎 callout after the focused heading")
        return block
