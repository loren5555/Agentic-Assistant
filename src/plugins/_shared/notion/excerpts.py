"""Protect credentials and transient attachment URLs in private research excerpts."""

from html import unescape
import re
from urllib.parse import parse_qsl, unquote, urlsplit

from assistant.runtime.invocations import redact_text

_ATTACHMENT = re.compile(
    r"!\[[^\]\n]*\]\((?:[^()\n]|\([^()\n]*\))*\)"
    r"|\b(?:attachment:|data:(?=[a-z]+/|;base64,|,)|file://)[^\s<>\]\)\"']+",
    re.IGNORECASE,
)
_WEB_URL = re.compile(r"\bhttps?://(?:\[[^\]\s]+\])?[^\s<>\[\]{}\"'`]+", re.IGNORECASE)
_SIGNED_QUERY_KEYS = {"awsaccesskeyid", "googleaccessid", "key-pair-id", "policy", "sig", "signature"}


def _safe_url(match: re.Match[str]) -> str:
    """Omit signed, credential-bearing or invalid links from research excerpts."""
    url = match.group()
    decoded_url = unescape(url).rstrip(").,;:")
    try:
        parts = urlsplit(decoded_url)
        host = parts.hostname or ""
        query_keys = {key.casefold() for key, _ in parse_qsl(parts.query, keep_blank_values=True)}
    except ValueError:
        return "[链接已省略]"
    if parts.username or parts.password:
        return "[链接已省略]"
    decoded_url = unquote(decoded_url)
    if (
        host in {"file.notion.so", "secure.notion-static.com"}
        or host.startswith("prod-files-secure.")
        or _SIGNED_QUERY_KEYS & query_keys
        or any(key.startswith(("x-amz-", "x-goog-")) for key in query_keys)
        or redact_text(decoded_url) != decoded_url
    ):
        return "[链接已省略]"
    return url


def prompt_data(value: object) -> object:
    """Remove attachments and recognizable credentials before serialization."""
    if isinstance(value, dict):
        return {key: prompt_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [prompt_data(item) for item in value]
    if isinstance(value, str):
        value = _ATTACHMENT.sub("[附件已省略]", value)
        return redact_text(_WEB_URL.sub(_safe_url, value))
    return value
