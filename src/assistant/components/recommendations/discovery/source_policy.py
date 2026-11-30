"""Keep supported primary links while excluding OpenReview from acquisition and reading.

Input origin: fresh discoveries and previously saved Discovery Pool candidates.
Output destination: candidates with a readable non-OpenReview source, or an exclusion.
Stored pool entries remain intact; this policy only prepares the current run.
"""

from urllib.parse import urlsplit

from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.recommendations.discovery.identity import candidate_identity


def is_openreview(url: str) -> bool:
    """Identify OpenReview pages and API hosts by their domain."""
    host = (urlsplit(url).hostname or "").lower()
    return host == "openreview.net" or host.endswith(".openreview.net")


def primary_candidate(candidate: PaperCandidate) -> PaperCandidate | None:
    """Prepare an independent source link without deleting discovery provenance."""
    url = candidate.url
    sources = [link for link in candidate.quality.sources if not is_openreview(link)]
    if is_openreview(url):
        if candidate.doi:
            url = "https://doi.org/" + candidate_identity(candidate).removeprefix("doi:")
        else:
            url = next((link for link in sources if urlsplit(link).scheme in {"http", "https"}), "")
        if not url:
            return None
    return candidate.model_copy(update={
        "url": url, "openreview_forum": "",
        "quality": candidate.quality.model_copy(update={"sources": sources}),
    })
