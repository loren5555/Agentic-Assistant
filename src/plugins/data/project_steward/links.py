"""Represent artifact references as native Notion page mentions or text links."""

import re
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID


_NOTION_HOSTS = {"notion.so", "www.notion.so", "app.notion.com", "www.notion.com"}
_PAGE_SUFFIX = re.compile(r"([a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$", re.IGNORECASE)
_MARKDOWN_URL = re.compile(r"""https?://[^\s<>"')\]]+""", re.IGNORECASE)


def uuid(value: str | None) -> str | None:
    try:
        return str(UUID(value)) if value else None
    except ValueError:
        return None


def http_url(value: str | None) -> str | None:
    if not value or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            return None
        return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query, parsed.fragment))
    except ValueError:
        return None


def notion_page_id(value: str | None) -> str | None:
    direct = uuid(value)
    if direct:
        return direct
    url = http_url(value)
    if url:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if host in _NOTION_HOSTS or host.endswith(".notion.site"):
            match = _PAGE_SUFFIX.search(parsed.path.rstrip("/"))
            if match:
                return uuid(match[1])
    return None


def review_key(page_id: str) -> str:
    """Keep the same Notion creation key for every review of a seed."""
    return "project-steward:" + sha256(f"review:{page_id}".encode()).hexdigest()


def reference(value: str | None) -> str | None:
    """Collapse a page ID and its different Notion URL forms to one identity."""
    return notion_page_id(value) or http_url(value)


def markdown_references(markdown: str) -> set[str]:
    return {ref for match in _MARKDOWN_URL.findall(markdown) if (ref := reference(match))}


def explicit_project_refs(*texts: str) -> list[str]:
    """Return bounded Notion page references to verify against the Projects data source."""
    refs = {}
    for text in texts:
        for match in _MARKDOWN_URL.finditer(text[:40_000]):
            if page_id := notion_page_id(match[0]):
                refs[page_id] = None
            if len(refs) == 8:
                return list(refs)
    return list(refs)


def durable_markdown(markdown: str) -> str:
    """Ignore refreshed signatures on the same Notion-hosted attachment."""
    def without_signature(match: re.Match) -> str:
        url = match[0]
        safe_url = http_url(url)
        if not safe_url:
            return url
        parsed = urlsplit(safe_url)
        host = parsed.hostname or ""
        if not host.startswith(("prod-files-secure.", "secure.notion-static.", "file.notion.so")):
            return url
        query = urlencode([
            (name, value) for name, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not name.casefold().startswith("x-amz-")
        ])
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment))

    return _MARKDOWN_URL.sub(without_signature, markdown)


def rich_text(value: str, *, url: str | None = None) -> list[dict]:
    """Split plain text at Notion's rich-text limit without parsing its contents."""
    return [
        {"type": "text", "text": {"content": value[start:start + 2000], **({"link": {"url": url}} if url else {})}}
        for start in range(0, len(value), 2000)
    ]


def paragraph(parts: list[dict]) -> dict:
    return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": parts}}


@dataclass(frozen=True)
class ArtifactLink:
    ref: str
    label: str

    def block(self, title: str, relevance: str | None) -> dict:
        if page_id := notion_page_id(self.ref):
            link = [{"type": "mention", "mention": {"type": "page", "page": {"id": page_id}}}]
        else:
            link = rich_text(title, url=self.ref)
        reason = rich_text(f" — {relevance}") if relevance else []
        return paragraph([*rich_text(f"{self.label} · "), *link, *reason])


def artifact_links(
    source_page_id: str | None, source_url: str | None, output_url: str | None, related_urls: tuple[str, ...] = (),
) -> tuple[ArtifactLink, ...]:
    """Identify the original material and retained output, once per destination."""
    source = reference(source_url) or notion_page_id(source_page_id)
    result = reference(output_url)
    artifacts = {}
    for value, label in ((source, "资料"), (result, "成果"), *((value, "来源记录") for value in related_urls)):
        if ref := reference(value):
            artifacts.setdefault(ref, ArtifactLink(ref, label))
    return tuple(artifacts.values())


def block_references(block: dict) -> set[str]:
    """Recognize native page links and links already maintained by the reader."""
    data = block.get(block["type"], {})
    refs = [data.get("url"), data.get("page_id")]
    for part in data.get("rich_text", []):
        if part["type"] == "mention":
            mention = part["mention"]
            refs.extend((mention.get("page", {}).get("id"), mention.get("link_preview", {}).get("url")))
        elif part["type"] == "text":
            payload = part["text"]
            refs.extend(((payload.get("link") or {}).get("url"), *markdown_references(payload["content"])))
        refs.append(part.get("href"))
    return {found for value in refs if (found := reference(value))}
