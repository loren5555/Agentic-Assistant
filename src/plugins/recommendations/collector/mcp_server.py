"""Register read-only scholarly metadata searches for a single MCP session."""

import asyncio
from datetime import date, timedelta

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from assistant.components.recommendations.collector.models import SearchDirection
from assistant.components.recommendations.tracking_context import TrackingFilter
from plugins.recommendations.collector.common import public_query
from plugins.recommendations.sources.aminer import recommend
from plugins.recommendations.sources.arxiv import ArxivSource


def register_tools(server, tools, options):
    """Share the host's source-call budget across the selected scholarly tools."""
    source = ArxivSource(options.get("arxiv", {}))
    remaining = int(options.get("max_queries", 6))
    day = options.get("day") or date.today().isoformat()
    frontier_days = int(options.get("frontier_days", 90))
    guard = TrackingFilter(options["privacy_filter"]) if "privacy_filter" in options else None
    lock = asyncio.Lock()
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False)

    async def reserve():
        """Charge every source invocation before a request can consume resources."""
        nonlocal remaining
        async with lock:
            if remaining <= 0:
                raise ToolError("Source tool budget exhausted; finish using existing evidence")
            remaining -= 1

    def direction_for(query, breadth, age):
        """Validate public terms before accessing a scholarly endpoint."""
        if guard and not guard.allows(query):
            raise ToolError("Use different public scholarly terms")
        query = public_query(query, source.settings.max_keywords)
        if not query or (guard and not guard.allows(query)):
            raise ToolError("Provide a short public technical query")
        return SearchDirection(query=query, breadth=breadth, age=age)

    if "search_arxiv" in tools:
        @server.tool(annotations=read_only)
        async def search_arxiv(query: str, breadth: str = "Core", age: str = "year",
                               newest_first: bool = False) -> dict:
            """Search arXiv metadata using only public technical keywords, never private notes or names.

            breadth: Core/Broader/Neighboring/Cross-disciplinary.
            age: week/month/quarter/half_year/year/three_years/older.
            Set newest_first for Frontier Radar's recent window instead of an age bucket.
            """
            await reserve()
            direction = direction_for(query, breadth, age)
            since = (date.fromisoformat(day) - timedelta(days=frontier_days - 1)).isoformat() if newest_first else None
            candidates, notes = await source.search(
                direction, day, 20, since=since, newest_first=newest_first, log_query=guard is None,
            )
            return {"candidates": [c.model_dump() for c in candidates], "limitations": notes}

    if "recommend_aminer" in tools and options.get("aminer_api_key"):
        requested = set()

        @server.tool(annotations=read_only)
        async def recommend_aminer(query: str, breadth: str = "Core") -> dict:
            """Get up to ten AMiner rec5 paper leads for public technical keywords only.

            Never include private notes or names. breadth: Core/Broader/Neighboring/Cross-disciplinary.
            Verify dates and claims at primary sources. This does not commission a research report.
            """
            await reserve()
            direction = direction_for(query, breadth, "year")
            topic = " ".join(source.query_terms(direction.query))
            if topic in requested:
                raise ToolError("AMiner topic already requested in this session")
            requested.add(topic)
            candidates = await recommend(direction.model_copy(update={"query": topic}), 10,
                                         api_key=options["aminer_api_key"], topics=(topic,) if guard else None)
            return {
                "candidates": [c.model_dump() for c in candidates],
                "limitations": ["AMiner recommendations do not establish an exact original date."],
            }
