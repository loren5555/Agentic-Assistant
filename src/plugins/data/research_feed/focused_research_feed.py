"""Publish verified Writer articles for watched Ideas to a dedicated Notion Feed."""

from logging import CRITICAL, getLogger

from notion_client.helpers import collect_paginated_api, get_id

from assistant.components.recommendations.focused import FocusedEdition, FocusedPaper
from assistant.components.recommendations.focused_articles import is_paper_page, manuscript_gap
from plugins._shared.notion.article import article_body, with_sources
from plugins._shared.notion.client import Client
from plugins._shared.notion.illustrations import IllustratedArticle
from plugins.data.sources.notion import plain_text, rich_text


_READY = "Article Ready"


class FocusedLeadConflict(ValueError):
    """A legacy lead already occupies the destination of a new article."""


class FocusedResearchFeed:
    """Keep historical leads separate from recoverable, illustrated article writes."""

    def __init__(self, token: str, data_source_id: str) -> None:
        """Bind the dedicated destination without opening a connection."""
        self.token = token
        self.data_source_id = data_source_id

    def publish(self, edition: FocusedEdition) -> None:
        """Skip legacy leads without a saved article, including on historical replay."""
        papers = [paper for paper in edition.papers if paper.article_id or paper.manuscript]
        if not papers:
            return
        # The SDK's error logs can include Notion payloads. The workflow logs a status only.
        with Client(auth=self.token, logger=getLogger(f"{__name__}.sdk"), log_level=CRITICAL) as client:
            fields = client.data_sources.retrieve(data_source_id=self.data_source_id)["properties"]
            if fields.get(_READY, {}).get("type") != "checkbox":
                raise ValueError("Focused Research Feed requires an Article Ready checkbox")
            conflicts = 0
            for paper in papers:
                try:
                    self._publish_article(client, edition.day, paper)
                except FocusedLeadConflict:
                    conflicts += 1
            if conflicts:
                raise FocusedLeadConflict(f"Preserved {conflicts} legacy leads without replacing their content")

    def _publish_article(self, client: Client, day: str, paper: FocusedPaper) -> None:
        """Create prose once and resume only the managed illustration and cover steps."""
        manuscript = paper.manuscript
        if not paper.article_id or not manuscript or manuscript_gap(manuscript, paper.url):
            raise ValueError("Focused publication requires a saved, ready manuscript")
        if not is_paper_page(paper.url):
            raise ValueError("Focused publication requires the verified primary source URL")

        key = f"article:{paper.stable_id}"
        matches = client.data_sources.query(
            data_source_id=self.data_source_id, result_type="page", page_size=2,
            filter={"or": [{"property": "Stable ID", "rich_text": {"equals": value}}
                           for value in (paper.stable_id, key)]},
        )["results"]
        if len(matches) > 1:
            raise ValueError("Multiple focused records for one source")
        if matches:
            page = client.pages.retrieve(page_id=matches[0]["id"])
            if plain_text(page["properties"]["Stable ID"]) == paper.stable_id:
                # A manually completed article may retain the original lead key.
                self._check_identity(page, paper.stable_id)
                if not page["properties"][_READY]["checkbox"]:
                    raise FocusedLeadConflict("Existing focused lead has no confirmed article")
                return
            self._check_identity(page, key)
            if page["properties"][_READY]["checkbox"]:
                return

        body = with_sources(article_body(manuscript.content, paper.title),
                            ("论文原文", paper.url), ("关联 Idea", paper.idea.url))
        article = IllustratedArticle(body, manuscript.illustrations, key)
        preview = article.feed_cover(manuscript.feed_visuals, key)
        if not matches:
            page = client.pages.create(
                parent={"type": "data_source_id", "data_source_id": self.data_source_id},
                properties={
                    "Title": {"title": rich_text(paper.title)},
                    "Recommendation Date": {"date": {"start": day}},
                    "Canonical URL": {"url": paper.url},
                    "Idea": {"relation": [{"id": paper.idea.page_id or get_id(paper.idea.url)}]},
                    "Why Read": {"rich_text": rich_text(paper.reason)},
                    "Stable ID": {"rich_text": rich_text(key)},
                    _READY: {"checkbox": False},
                },
                markdown=article.stage(client),
            )
            self._check_identity(page, key)
        page_id = page["id"]
        article.complete(client, page_id)
        page = client.pages.retrieve(page_id=page_id)
        self._check_identity(page, key)
        # Source figures are rendered from Markdown, independently of managed uploads.
        blocks = collect_paginated_api(client.blocks.children.list, block_id=page_id, page_size=100)
        text_blocks = (block[block["type"]] for block in blocks if "rich_text" in block.get(block["type"], {}))
        if not any(plain_text(block).strip() for block in text_blocks):
            raise ValueError("Focused article body missing on readback")
        expected = len(manuscript.feed_visuals.body_figures) if manuscript.feed_visuals else 0
        if sum(block["type"] in {"image", "embed"} for block in blocks) < expected:
            raise ValueError("Focused article illustrations missing on readback")
        article.fill_feed_cover(client, page, preview)
        client.pages.update(page_id=page_id, properties={_READY: {"checkbox": True}})
        saved = client.pages.retrieve(page_id=page_id)
        self._check_identity(saved, key)
        if not saved["properties"][_READY]["checkbox"]:
            raise ValueError("Notion did not confirm the focused article's visibility")

    def _check_identity(self, page: dict, key: str) -> None:
        """Reject moved or repurposed destinations before completing a partial write."""
        source = page["parent"].get("data_source_id", "")
        if (source.replace("-", "") != self.data_source_id.replace("-", "")
                or page.get("archived") or page.get("in_trash")
                or plain_text(page["properties"]["Stable ID"]) != key):
            raise ValueError("Focused article destination or Stable ID changed")
