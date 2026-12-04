"""Expose bounded public arXiv tools only to one weekly Codex invocation.

Input origin: the Collector host passes nonsecret source settings and call budgets
through environment variables. The source requires no account credentials.
Output destination: structured public source material returned over MCP stdio.
No Notion, database mutation, shell or arbitrary URL fetch tools are exposed.
"""

import asyncio
from datetime import date, timedelta
import json
import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from assistant.components.recommendations.collector.models import SearchDirection
from plugins.recommendations.collector.common import public_query
from plugins.recommendations.sources.arxiv import ArxivSource


def build_server():
    """Register source tools with a shared per-run API-call budget."""
    server = MCPServer("research_sources", log_level="WARNING")
    options = json.loads(os.environ.get("ASSISTANT_COLLECTOR_SOURCE_CONFIG", "{}"))
    source = ArxivSource(options)
    remaining = int(os.environ.get("ASSISTANT_COLLECTOR_MAX_QUERIES", "6"))
    day = os.environ["ASSISTANT_COLLECTOR_DAY"]
    frontier_days = int(os.environ.get("ASSISTANT_COLLECTOR_FRONTIER_DAYS", "90"))
    lock = asyncio.Lock()

    async def reserve():
        """Charge every source invocation before a request can consume resources."""
        nonlocal remaining
        async with lock:
            if remaining <= 0:
                raise ValueError(
                    "Source tool budget exhausted; finish using existing evidence"
                )
            remaining -= 1

    @server.tool(
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False)
    )
    async def search_arxiv(query: str, breadth: str, age: str, newest_first: bool = False) -> dict:
        """Find arXiv preprint metadata. breadth: Core/Broader/Neighboring/Cross-disciplinary.

        age: week/month/quarter/half_year/year/three_years/older. Use concrete English
        queries from the coverage brief. Set newest_first for Frontier Radar's recent window.
        Results preserve original titles and dates.
        """
        await reserve()
        query = public_query(query, source.settings.max_keywords)
        if not query:
            raise ValueError("Provide a short public technical query")
        direction = SearchDirection(query=query, breadth=breadth, age=age)
        since = (date.fromisoformat(day) - timedelta(days=frontier_days - 1)).isoformat() if newest_first else None
        candidates, notes = await source.search(direction, day, 20, since=since, newest_first=newest_first)
        return {
            "candidates": [c.model_dump() for c in candidates],
            "limitations": notes,
        }

    return server


if __name__ == "__main__":
    build_server().run(transport="stdio")
