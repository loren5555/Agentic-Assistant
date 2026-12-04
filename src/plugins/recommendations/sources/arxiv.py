"""Search arXiv metadata for the newspaper's coverage-aware acquisition queries.

Input origin: Collector search directions and inclusive publication-date windows.
Output destination: attributed candidates for Discovery Pool; abstracts are metadata,
not proof that a full paper has been read. Requests follow the arXiv API pacing rule.
"""

import asyncio
import shlex
from time import monotonic
from xml.etree import ElementTree

import httpx
from pydantic import BaseModel, ConfigDict, Field

from assistant.components.recommendations.collector.policy import age_bounds
from assistant.components.recommendations.discovery.models import PaperCandidate, SourceQuality
from logger import get_logger, trace_call

NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class ArxivSettings(BaseModel):
    """Bound query size, request time, and request frequency."""

    model_config = ConfigDict(extra="forbid")
    timeout_seconds: float = Field(default=45, gt=0)
    interval_seconds: float = Field(default=3, ge=3)
    max_keywords: int = Field(default=5, gt=0, strict=True)


class ArxivSource:
    """Retrieve bibliographic evidence independently of subscription-backed models."""

    def __init__(self, options) -> None:
        """Bind request settings without making a network request."""
        self.settings = ArxivSettings.model_validate(options)
        self.lock = asyncio.Lock()
        self.last_request = 0.0
        self.logger = get_logger("plugins.recommendations.sources.arxiv")

    def query_terms(self, query: str) -> tuple[str, ...]:
        """Keep the first configured number of terms, including quoted phrases."""
        words = shlex.split(query)[:self.settings.max_keywords]
        return tuple(word.replace('"', '') for word in words)

    @trace_call("tool", "arxiv.search")
    async def search(self, direction, day: str, limit: int, *, since: str | None = None,
                     log_query: bool = True, newest_first: bool = False):
        """Read one bounded Atom feed within a coverage cell's date range."""
        start, end = (since, day) if since is not None else age_bounds(day, direction.age)
        start = max(start, "1991-01-01").replace("-", "")
        end = end.replace("-", "")
        terms = self.query_terms(direction.query)
        query = " AND ".join(f'all:"{word}"' for word in terms)
        if not query or limit <= 0:
            return [], []
        parameters = {
            "search_query": f"({query}) AND submittedDate:[{start}0000 TO {end}2359]",
            "start": 0, "max_results": min(limit, 50),
            "sortBy": "submittedDate" if newest_first else "relevance", "sortOrder": "descending",
        }
        summary = f"{len(terms)} terms"
        if log_query:
            summary = f"{summary} {shlex.join(terms)!r}"
        self.logger.info("arXiv search started: topic=%s from=%s to=%s.", summary, start, end)
        async with self.lock:
            await asyncio.sleep(max(0, self.settings.interval_seconds - (monotonic() - self.last_request)))
            self.last_request = monotonic()
            async with httpx.AsyncClient(timeout=self.settings.timeout_seconds, follow_redirects=True) as client:
                response = await client.get("https://export.arxiv.org/api/query", params=parameters)
                response.raise_for_status()
        root = ElementTree.fromstring(response.text)
        candidates = []
        for entry in root.findall("atom:entry", NS):
            url = entry.findtext("atom:id", "", NS).replace("http://", "https://", 1)
            if "/api/errors" in url:
                raise ValueError("arXiv rejected the metadata query: " + entry.findtext("atom:summary", "", NS))
            title = " ".join(entry.findtext("atom:title", "", NS).split())
            if not url or not title:
                continue
            candidates.append(PaperCandidate(
                id=url, title=title, url=url,
                published_date=entry.findtext("atom:published", "", NS)[:10],
                doi=entry.findtext("arxiv:doi", "", NS),
                summary=" ".join(entry.findtext("atom:summary", "", NS).split()),
                discovery_sources=["arxiv"], breadth=direction.breadth,
                discovery_reason=direction.reason or direction.query,
                topics=[tag.get("term", "") for tag in entry.findall("atom:category", NS)],
                quality=SourceQuality(status="Preprint", sources=[url], authors=[
                    author.findtext("atom:name", "", NS) for author in entry.findall("atom:author", NS)
                ]),
            ))
        self.logger.info("arXiv search completed: topic=%s candidates=%d.", summary, len(candidates))
        return candidates, []
