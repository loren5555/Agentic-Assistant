"""Keep bounded public search history separate from private Idea records."""

from datetime import date
import re
import shlex
import unicodedata

from pydantic import BaseModel, Field

from assistant.components.recommendations.collector.models import CollectionResult, SearchDirection
from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.models import DiscoveryResult, PaperCandidate
from assistant.components.recommendations.discovery.source_policy import is_public_web_url
from assistant.components.recommendations.focused_queries import public_search_phrase


def period(day: str, mode: str) -> str:
    """Identify the daily scan or ISO week covering a research date."""
    if mode == "light":
        return day
    if mode == "deep":
        year, week, _ = date.fromisoformat(day).isocalendar()
        return f"{year}-W{week:02d}"
    raise ValueError(f"Unknown collection mode: {mode}")


def paper_keys(candidate: PaperCandidate) -> set[str]:
    """Recognize DOI and URL aliases, normalized titles and earlier AMiner keys."""
    title = "".join(char for char in unicodedata.normalize("NFKC", candidate.title).casefold() if char.isalnum())
    keys = {candidate_identity(candidate), candidate_identity(candidate.model_copy(update={"doi": ""}))}
    if title:
        keys.add(f"title:{title}")
    if candidate.id.startswith("aminer:"):
        keys.add(candidate.id)
    return keys


def _query(value: str) -> str:
    """Retain bounded scholarly phrases without channel prefixes or diagnostics."""
    try:
        terms = shlex.split(value)
    except ValueError:
        return ""
    if not 1 <= len(terms) <= 12 or not all(public_search_phrase(term) for term in terms):
        return ""
    return shlex.join(terms)


class TrackingBatch(BaseModel):
    """Reuse one public acquisition while the watch and its period are unchanged."""

    period: str
    fingerprint: str
    result: CollectionResult


class TrackingHistory(BaseModel):
    """Retain one batch per intensity and a bounded bibliography per Idea."""

    directions: list[SearchDirection] = Field(default_factory=list)
    recent_queries: list[str] = Field(default_factory=list)
    known: list[PaperCandidate] = Field(default_factory=list)
    batches: dict[str, TrackingBatch] = Field(default_factory=dict)

    def remember(self, day: str, fingerprint: str, result: CollectionResult, limit: int) -> None:
        """Preserve the last deep plan across daily scans and unsuccessful attempts."""
        discovery = result.discovery
        queries = [
            query for report in discovery.column_reports.values() for label in report.queries
            if (query := _query(label.split(": ", 1)[-1]))
        ]
        self.recent_queries = list(dict.fromkeys(queries + self.recent_queries))[:40]
        directions = [
            direction.model_copy(update={"query": query, "reason": ""})
            for direction in result.directions[:20] if (query := _query(direction.query))
        ]
        if result.mode == "deep" and directions:
            self.directions = directions
        leads = [
            PaperCandidate(id=candidate_identity(c), title=c.title, url=c.url, doi=c.doi,
                           discovery_sources=c.discovery_sources, quality=c.quality)
            for c in discovery.candidates[:100] if c.kind == "Paper" and not c.demo and is_public_web_url(c.url)
        ]
        known = {}
        for candidate in leads + self.known:
            known.setdefault(candidate.id, PaperCandidate(id=candidate.id, title=candidate.title, url=candidate.url))
        self.known = list(known.values())[:limit]
        if not leads and (result.failures or discovery.source_failures):
            return
        self.batches[result.mode] = TrackingBatch(
            period=period(day, result.mode), fingerprint=fingerprint,
            result=CollectionResult(
                purpose="tracking", mode=result.mode, directions=directions, failures=result.failures,
                discovery=DiscoveryResult(candidates=leads, notes=[], active_topics=discovery.active_topics,
                                          source_failures=discovery.source_failures),
            ),
        )


def pool_matches(candidate: PaperCandidate, topics: list[str]) -> bool:
    """Keep only public Pool papers matching a theme for the local ranking pass."""
    if candidate.kind != "Paper" or candidate.demo or not is_public_web_url(candidate.url):
        return False
    text = " ".join((candidate.title, candidate.summary, *candidate.topics)).casefold()
    words = set(re.findall(r"\w+", text))
    return any(set(re.findall(r"\w+", topic.casefold())) <= words for topic in topics)
