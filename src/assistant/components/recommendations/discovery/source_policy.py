"""Keep supported primary links while excluding OpenReview from acquisition and reading.

Input origin: fresh discoveries and previously saved Discovery Pool candidates.
Output destination: candidates with a readable non-OpenReview source, or an exclusion.
Stored pool entries remain intact; this policy only prepares the current run.
"""

from ipaddress import ip_address
from urllib.parse import urlsplit

from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.recommendations.discovery.identity import candidate_identity


def is_openreview(url: str) -> bool:
    """Identify OpenReview pages and API hosts by their domain."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return host == "openreview.net" or host.endswith(".openreview.net")


def is_public_web_url(url: str) -> bool:
    """Accept HTTP(S) source links with a public host and no embedded credentials."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        if parts.scheme not in {"http", "https"} or not host or parts.username is not None:
            return False
    except ValueError:
        return False
    try:
        address = ip_address(host)
        return address.is_global and not address.is_multicast
    except ValueError:
        return (
            "." in host and not host.replace(".", "").isdigit()
            and not host.endswith((".localhost", ".local", ".internal"))
            and not any(char.isspace() or char in "\\%" for char in host)
        )


def primary_candidate(candidate: PaperCandidate, *, allow_title_lookup: bool = False) -> PaperCandidate | None:
    """Prepare an independent source link without deleting discovery provenance."""
    url = candidate.url
    sources = [link for link in candidate.quality.sources if not is_openreview(link)]
    if is_openreview(url):
        if candidate.doi:
            url = "https://doi.org/" + candidate_identity(candidate).removeprefix("doi:")
        else:
            url = next((link for link in sources if is_public_web_url(link)), "")
        if not url and not (allow_title_lookup and candidate.title.strip()):
            return None
    return candidate.model_copy(update={
        "url": url, "openreview_forum": "",
        "quality": candidate.quality.model_copy(update={"sources": sources}),
    })
