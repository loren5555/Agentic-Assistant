"""Look up current research notes without loading Tasks or initializing a writer."""

from collections.abc import Mapping

import httpx
from notion_client.errors import APIResponseError, RequestTimeoutError

from assistant.components.data.research_context import ResearchContext
from logger import get_logger
from plugins._shared.notion.catalog import terms
from plugins._shared.notion.client import Client
from plugins._shared.notion.excerpts import prompt_data
from plugins.data.sources.notion import plain_text

from .links import markdown_references, review_key, uuid


def excerpt(text: str, limit: int) -> str:
    """Preserve opening human notes and the most recent appended understanding."""
    if len(text) <= limit:
        return text
    first = limit // 3
    return text[:first] + "\n[…]\n" + text[-(limit - first - 5):]


class NotionResearchContext:
    """Search recent active project goals and fetch only the strongest matches."""

    def __init__(self, options: Mapping[str, object]):
        """Retain the read destination independently of the Steward's Tasks pair."""
        self.source = uuid(str(options.get("projects_data_source_id") or ""))
        self.token = str(options.get("token") or "")

    def search(self, query: str, *, limit: int = 3) -> list[ResearchContext]:
        """Read the latest private context. Optional lookup failures leave primary work available."""
        if not self.source or limit <= 0:
            return []
        try:
            with Client(auth=self.token) as client:
                return self._search(client, query.strip(), min(limit, 3))
        except (APIResponseError, RequestTimeoutError, httpx.TransportError) as error:
            get_logger("plugins.research_context").warning(
                "Project context unavailable. Continuing without it: %s.", type(error).__name__,
            )
            return []

    def _search(self, client: Client, query: str, limit: int) -> list[ResearchContext]:
        """Rank by explicit references, topic and goal before fetching excerpts."""
        batch = client.data_sources.query(
            data_source_id=self.source, result_type="page", page_size=100,
            filter={"or": [{"property": "Status", "select": {"equals": status}}
                           for status in ("Active", "Planning")]},
            sorts=[{"timestamp": "last_edited_time", "direction": "descending"}],
        )
        refs = markdown_references(query)
        seed_keys = {review_key(ref) for ref in refs if uuid(ref)}
        keywords = set(terms(query)[:40])
        candidates = []
        for page in batch["results"]:
            if page.get("in_trash") or page.get("archived"):
                continue
            props = page["properties"]
            title = plain_text(props["Name"])
            goal = plain_text(props["Goal"])
            status = (props["Status"].get("select") or {}).get("name")
            if status not in {"Active", "Planning"}:
                continue
            score = 4 * len(keywords.intersection(terms(title))) + len(keywords.intersection(terms(goal)))
            linked = uuid(page["id"]) in refs or plain_text(props.get("Steward Key", {})) in seed_keys
            if linked or title and title.casefold() in query.casefold():
                score += 200
            if score or not query:
                candidates.append((score, page, title, goal, status))

        results = []
        for _, page, title, goal, status in sorted(candidates, key=lambda row: -row[0])[:limit]:
            body = client.pages.retrieve_markdown(page_id=page["id"])
            text = body["markdown"]
            results.append(ResearchContext(
                title=prompt_data(title[:200]), url=page["url"], goal=prompt_data(goal[:500]),
                text=prompt_data(excerpt(text, 2400)), status=status,
                truncated=bool(batch["has_more"] or body["truncated"] or body["unknown_block_ids"]
                               or len(text) > 2400 or len(goal) > 500 or len(title) > 200),
            ))
        return results
