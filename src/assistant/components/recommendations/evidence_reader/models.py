"""Primary reading evidence.

Input origin:
    A shortlisted discovery and the source pages actually accessed.
Output destination:
    Recommender receives original excerpts, reading scope and source-quality context.
Responsibility:
    Keep source material separate from reader-generated synopsis and inference.
"""

from calendar import month_abbr, month_name
from datetime import date
import re
from typing import Literal
from unicodedata import normalize
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.models import PaperCandidate, SourceQuality
from assistant.components.recommendations.discovery.source_policy import is_openreview, is_public_web_url
from assistant.runtime.records import ExecutionProcess


class ReviewDiscussion(BaseModel):
    """Preserve one public note's role, raw scale, thread and source link."""
    model_config = ConfigDict(extra="forbid")
    id: str
    role: str
    reply_to: str = ""
    url: str
    modified: str = ""
    content: dict[str, str] = Field(default_factory=dict)


class PaperFigure(BaseModel):
    """A representative illustration observed on the primary publication."""

    model_config = ConfigDict(extra="forbid")
    image_url: str
    source_url: str
    caption: str


def is_primary_evidence_url(url: str) -> bool:
    """Exclude unsupported and known index-only hosts from primary evidence."""
    if not is_public_web_url(url) or is_openreview(url):
        return False
    host = (urlsplit(url).hostname or "").rstrip(".")
    return not any(host == index or host.endswith(f".{index}") for index in (
        "aminer.cn", "aminer.org", "semanticscholar.org", "scholar.google.com",
    ))


def _normalized_name(value: str) -> str:
    return "".join(char for char in normalize("NFKC", value).casefold() if char.isalnum())


def _family_names(names: list[str]) -> set[str]:
    parts = (name.partition(",")[0].split() for name in names)
    return {_normalized_name(tokens[-1]) for tokens in parts if tokens} - {""}


def conflicting_authors(expected: list[str], observed: list[str]) -> bool:
    """Detect a contradictory byline when both lists contain usable family names."""
    expected_names = _family_names(expected)
    observed_names = _family_names(observed)
    return bool(expected_names and observed_names and expected_names.isdisjoint(observed_names))


def _bibliographic_ids(url: str, doi: str = "") -> set[str]:
    record = PaperCandidate(id="", title="", url=url if is_public_web_url(url) else "", doi=doi)
    identifiers = {candidate_identity(record), candidate_identity(record.model_copy(update={"doi": ""}))}
    return {
        value.replace("doi:10.48550/arxiv.", "arxiv:", 1) if value.startswith("doi:10.48550/arxiv.") else value
        for value in identifiers if value.startswith(("doi:", "arxiv:"))
    }


def _consistent_ids(identifiers: set[str]) -> bool:
    return all(sum(value.startswith(prefix) for value in identifiers) <= 1 for prefix in ("doi:", "arxiv:"))


def same_source_record(first: str, second: str) -> bool:
    """Compare public primary URLs, including versioned arXiv links."""
    if not (is_primary_evidence_url(first) and is_primary_evidence_url(second)):
        return False
    return candidate_identity(PaperCandidate(id="", title="", url=first)) == candidate_identity(
        PaperCandidate(id="", title="", url=second)
    )


def _date_appears_in_excerpt(day: date, excerpt: str) -> bool:
    excerpt = normalize("NFKC", excerpt)
    if re.search(
        r"\b(?:updated|modified|retrieved|accessed|birthday|born|revised|copyright|received|accepted)\b"
        r"|更新|修订|出生|访问日期|收稿|录用", excerpt, re.I,
    ):
        return False
    month_number = f"0?{day.month}" if day.month < 10 else str(day.month)
    day_number = f"0?{day.day}" if day.day < 10 else str(day.day)
    month_word = rf"(?:{month_name[day.month]}|{month_abbr[day.month]})\.?"
    year = rf"{day.year:04d}"
    patterns = (
        rf"{year}[-./]{month_number}[-./]{day_number}",
        rf"{year}年\s*{month_number}月\s*{day_number}日",
        rf"{month_word}\s+{day_number}(?:st|nd|rd|th)?,?\s+{year}",
        rf"{day_number}(?:st|nd|rd|th)?\s+{month_word},?\s+{year}",
    )
    return any(re.search(rf"(?<!\d){pattern}(?!\d)", excerpt, re.I) for pattern in patterns)


class ResolvedSource(BaseModel):
    """Same-work primary record and attributable first public date, when found."""

    model_config = ConfigDict(extra="forbid")

    title: str
    url: str
    identity_source_url: str
    doi: str = ""
    published_date: str = ""
    date_source_url: str = ""
    date_evidence: str = ""

    def matches(self, candidate: PaperCandidate, authors: list[str], *, content_url: str = "") -> bool:
        """Corroborate the work's identity and bind available excerpts to its record."""
        expected_title, source_title = _normalized_name(candidate.title), _normalized_name(self.title)
        if not source_title or (expected_title and expected_title != source_title):
            return False
        if not all(is_primary_evidence_url(url) for url in (self.url, self.identity_source_url)):
            return False
        original_ids = _bibliographic_ids(candidate.url, candidate.doi)
        resolved_ids = (_bibliographic_ids(self.url, self.doi)
                        | _bibliographic_ids(self.identity_source_url))
        content_ids = _bibliographic_ids(content_url)
        if not _consistent_ids(original_ids | resolved_ids | content_ids):
            return False
        if content_url and not (resolved_ids & content_ids
                                or same_source_record(content_url, self.url)
                                or same_source_record(content_url, self.identity_source_url)):
            return False
        if original_ids & resolved_ids:
            return True
        if same_source_record(candidate.url, self.url) or same_source_record(candidate.url, self.identity_source_url):
            return True
        original_authors = _family_names(candidate.quality.authors)
        resolved_authors = _family_names(authors)
        return bool(expected_title and (not original_authors or original_authors & resolved_authors))

    def attributable_date(self) -> str:
        """Apply an exact calendar date only with an independent primary citation."""
        if not (is_primary_evidence_url(self.date_source_url) and 0 < len(self.date_evidence.split()) <= 25):
            return ""
        source_ids = _bibliographic_ids(self.url, self.doi) | _bibliographic_ids(self.identity_source_url)
        date_ids = _bibliographic_ids(self.date_source_url)
        if not _consistent_ids(source_ids | date_ids):
            return ""
        if not (source_ids & date_ids or same_source_record(self.url, self.date_source_url)
                or same_source_record(self.identity_source_url, self.date_source_url)):
            return ""
        if (any(value.startswith("arxiv:") for value in date_ids)
                and re.search(r"\bv(?:[2-9]|\d{2,})\b", self.date_evidence, re.I)):
            return ""
        try:
            day = date.fromisoformat(self.published_date)
            if day.isoformat() == self.published_date and _date_appears_in_excerpt(day, self.date_evidence):
                return self.published_date
        except ValueError:
            pass
        return ""


class PaperEvidence(BaseModel):
    """Preserve exactly what was accessible to the recommendation agent.

    Attributes:
        primary_source: Whether the supplied content came from a primary source.
        full_text: Whether complete text was actually retrieved.
        text: Readable source material, not a model-generated substitute.
        source_url: Location of that material.
        failure: Retrieval failure or incompleteness explanation.
        reading_scope: Actual accessible material, such as abstract or excerpts.
        resolved_source: Verified original identity and date provenance when established.
        evidence_depth: Whether reading was limited to the abstract or included substantive material.
        summary: Reader-generated synopsis, kept separate from source excerpts.
        writing_read: Workflow checkpoint indicating how article notes were obtained.
        limitations: Missing sections and unsupported claims the reader identified.
        process: Provider events and usage, attached after execution.
    """

    model_config = ConfigDict(extra="forbid")

    primary_source: bool
    full_text: bool
    text: str
    source_url: str
    failure: str = ""
    quality: SourceQuality = Field(default_factory=SourceQuality)
    reading_scope: str = "部分原文"
    summary: str = ""
    figure: PaperFigure | None = None
    limitations: list[str] = Field(default_factory=list)
    process: SkipJsonSchema[ExecutionProcess | None] = None
    discussions: SkipJsonSchema[list[ReviewDiscussion]] = Field(default_factory=list)
    discussion_limitations: list[str] = Field(default_factory=list)
    resolved_source: ResolvedSource | None = None
    evidence_depth: Literal["abstract", "substantive"] | None = None
    writing_read: SkipJsonSchema[Literal["initial", "reused", "expanded", "fallback"] | None] = Field(
        default=None, exclude=True,
    )


def resolved_candidate(candidate: PaperCandidate, evidence: PaperEvidence) -> PaperCandidate:
    """Apply verified primary metadata while preserving the discovery record ID."""
    source = getattr(evidence, "resolved_source", None)
    if (not evidence.primary_source or source is None or not is_primary_evidence_url(evidence.source_url)
            or not source.matches(candidate, evidence.quality.authors, content_url=evidence.source_url)):
        return candidate
    return candidate.model_copy(update={
        "title": source.title,
        "url": source.url,
        "doi": candidate.doi or source.doi,
        "published_date": source.attributable_date() or candidate.published_date,
        "openreview_forum": "",
    })
