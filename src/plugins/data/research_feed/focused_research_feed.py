"""Archive the selected papers from a saved focused edition in Notion."""

from logging import CRITICAL, getLogger

from notion_client.helpers import get_id

from assistant.components.recommendations.focused import FocusedEdition
from assistant.runtime.records import digest
from plugins._shared.notion.client import Client
from plugins.data.sources.notion import plain_text, rich_text


class FocusedResearchFeed:
    def __init__(self, token: str, data_source_id: str) -> None:
        self.token = token
        self.data_source_id = data_source_id

    def publish(self, edition: FocusedEdition) -> None:
        """Create missing rows and leave existing rows available for manual editing."""
        if not edition.papers:
            return
        # The SDK's error logs can include Notion payloads. The workflow logs a status only.
        with Client(auth=self.token, logger=getLogger(f"{__name__}.sdk"), log_level=CRITICAL) as client:
            for paper in edition.papers:
                key = digest(f"focused-research-feed:{paper.url}")
                matches = client.data_sources.query(
                    data_source_id=self.data_source_id,
                    result_type="page",
                    page_size=1,
                    filter={"property": "Stable ID", "rich_text": {"equals": key}},
                )
                if matches["results"]:
                    continue
                page = client.pages.create(
                    parent={"type": "data_source_id", "data_source_id": self.data_source_id},
                    properties={
                        "Title": {"title": rich_text(paper.title)},
                        "Recommendation Date": {"date": {"start": edition.day}},
                        "Canonical URL": {"url": paper.url},
                        "Idea": {"relation": [{"id": paper.idea.page_id or get_id(paper.idea.url)}]},
                        "Why Read": {"rich_text": rich_text(paper.reason)},
                        "Stable ID": {"rich_text": rich_text(key)},
                    },
                )
                if plain_text(page.get("properties", {}).get("Stable ID", {})) != key:
                    raise ValueError("Notion did not confirm the focused paper's Stable ID")
