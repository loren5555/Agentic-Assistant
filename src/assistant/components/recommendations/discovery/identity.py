"""Normalize paper identities shared by discovery, deduplication and publication."""

import re
from unicodedata import normalize
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from assistant.components.recommendations.discovery.models import PaperCandidate


def normalized_title(title: str) -> str:
    """Normalize Unicode, capitalization and whitespace for exact title comparisons."""
    return " ".join(normalize("NFKC", title).casefold().split())


def same_title_lead(first: PaperCandidate, second: PaperCandidate) -> bool:
    """Join a title-only lead to a source record when known metadata agrees."""
    if bool(first.url) == bool(second.url) or normalized_title(first.title) != normalized_title(second.title):
        return False
    prior_id, later_id = candidate_identity(first), candidate_identity(second)
    if prior_id.startswith("doi:") and later_id.startswith("doi:") and prior_id != later_id:
        return False
    earlier = {normalized_title(name) for name in first.quality.authors if name.strip()}
    later = {normalized_title(name) for name in second.quality.authors if name.strip()}
    return earlier <= later or later <= earlier


def candidate_identity(candidate: PaperCandidate) -> str:
    """Use a DOI, version-independent arXiv ID, or canonical source URL.

    Args:
        candidate: Bibliographic metadata from discovery.

    Returns:
        Stable identity shared by the local index and Research Feed.
    """
    doi = candidate.doi.strip().lower()
    doi = doi.removeprefix("https://doi.org/").removeprefix("http://doi.org/")
    doi = doi.removeprefix("doi:").strip()
    parts = urlsplit(candidate.url)
    if not doi and parts.hostname in {"doi.org", "dx.doi.org"}:
        doi = parts.path.lstrip("/").lower()
    if doi:
        return f"doi:{doi}"
    if candidate.demo or parts.scheme not in {"http", "https"}:
        return candidate.id
    if parts.hostname in {"openreview.net", "www.openreview.net"}:
        forum = dict(parse_qsl(parts.query)).get("id")
        if forum:
            return f"openreview:{forum}"
    if parts.hostname in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        identifier = re.sub(r"^/(abs|pdf|html)/", "", parts.path).removesuffix(".pdf")
        identifier = re.sub(r"v\d+$", "", identifier)
        return f"arxiv:{identifier}"
    query = urlencode(sorted(
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"ref", "source"}
    ))
    canonical = urlunsplit(("https", parts.netloc.lower(), parts.path.rstrip("/"), query, ""))
    return f"url:{canonical}"
