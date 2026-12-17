"""Render manuscripts below Notion's page title."""

import re


def article_body(content: str, title: str) -> str:
    """Remove only a leading copy of the title, keeping topical headings intact."""
    body = content.strip()
    first, _, rest = body.partition("\n")
    heading = re.fullmatch(r"#{1,3}\s+(.+)", first.strip())
    if heading and heading[1].strip().removeprefix("**").removesuffix("**") == title.strip():
        body = rest.lstrip()
    if not body:
        raise ValueError("An article needs text beyond its page title")
    return body


def with_sources(body: str, *links: tuple[str, object]) -> str:
    """Append distinct web links not already cited in the article."""
    references = []
    seen = set()
    for label, url in links:
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            continue
        if url in seen or f"]({url})" in body or f"<{url}>" in body:
            continue
        seen.add(url)
        references.append(f"[{label}]({url})")
    return body + "\n\n" + " · ".join(references) if references else body
