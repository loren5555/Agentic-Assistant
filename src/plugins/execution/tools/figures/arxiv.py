"""Extract complete, numbered figures from one public arXiv HTML paper."""

from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
import re
from urllib.parse import urljoin

_ARXIV = "https://arxiv.org/html/"
_ID = r"[0-9]{4}\.[0-9]{4,5}"
_VERSION = rf"{_ID}v[1-9][0-9]{{0,3}}"
_ANCHOR = r"[a-zA-Z0-9_.:-]{1,90}"
NUMBER = r"[A-Za-z]?[0-9]{1,4}(?:\.[0-9]{1,3})?"
_LABEL = re.compile(rf"^(?:Figure|Fig\.?)\s+({NUMBER})\s*[:.\-–—]\s*(.+)$", re.I)
_ASSET = re.compile(r"(?:[A-Za-z0-9_-][A-Za-z0-9_.~-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.~-]*\.(?:png|jpe?g|svg)", re.I)


def paper_id(source_url: str) -> str:
    """Construct all network requests from public identifiers, never arbitrary URLs."""
    match = re.fullmatch(
        rf"https://arxiv\.org/(?:abs|pdf|html)/({_VERSION}|{_ID})(?:\.pdf)?(?:#{_ANCHOR})?", source_url
    )
    if not match:
        raise ValueError("Use a public https://arxiv.org/abs, /pdf or /html paper URL")
    return match[1]


@dataclass(frozen=True)
class Figure:
    number: str
    caption: str
    source_url: str
    image_url: str

    def __post_init__(self) -> None:
        """Apply the same paper, version and path restrictions when reading stored references."""
        identifier = paper_id(self.source_url)
        prefix = _ARXIV + identifier
        if (not re.fullmatch(_VERSION, identifier) or self.source_url.partition("#")[0] != prefix
                or not self.image_url.startswith(prefix + "/") or len(self.image_url) > 512
                or not _ASSET.fullmatch(self.image_url[len(prefix) + 1:])
                or not re.fullmatch(NUMBER, self.number) or not self.caption.strip()):
            raise ValueError("Invalid or mismatched arXiv figure")

    def markdown(self) -> str:
        """Link the original figure next to the Writer's own explanation."""
        return (f"![图 {self.number}]({self.image_url})\n\n"
                f"[原文图 {self.number} · arXiv:{paper_id(self.source_url)}]({self.source_url})")


class _Paper(HTMLParser):
    """Keep captions local to a figure. Never treat one panel as the whole figure."""

    def __init__(self) -> None:
        super().__init__()
        self.version = ""
        self.depth = 0
        self.candidates = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "a" and not self.version:
            match = re.fullmatch(rf"/abs/({_VERSION})", attributes.get("href") or "")
            if match and attributes.get("title") == "Back to abstract page":
                self.version = match[1]
        if tag == "figure":
            self.depth += 1
            if self.depth == 1:
                self.anchor = attributes.get("id") or ""
                self.images = []
                self.caption = []
                self.in_caption = self.in_math = False
            else:
                self.images.append("")  # Reject compound figures, including nested panels.
        if self.depth != 1:
            return
        if tag == "figcaption":
            self.in_caption = True
        elif self.in_caption and tag == "math" and attributes.get("alttext"):
            self.caption.append(attributes["alttext"])
            self.in_math = True
        elif not self.in_caption and tag in {"object", "img"}:
            self.images.append(attributes.get("data" if tag == "object" else "src") or "")

    def handle_data(self, data):
        if self.depth == 1 and self.in_caption and not self.in_math:
            self.caption.append(data)

    def handle_endtag(self, tag):
        if tag == "figure" and self.depth:
            self.depth -= 1
            if not self.depth and len(self.images) == 1:
                caption = " ".join("".join(self.caption).split())
                if match := _LABEL.fullmatch(caption):
                    self.candidates.append((match[1], match[2][:1500], self.anchor, self.images[0]))
        elif tag == "figcaption":
            self.in_caption = False
        elif tag == "math":
            self.in_math = False


def extract(html: bytes, identifier: str, number: str) -> list[Figure]:
    """Pin an unversioned lookup to the original version before accepting relative paths."""
    paper = _Paper()
    paper.feed(html.decode("utf-8"))
    paper.close()
    version = paper.version or identifier
    if identifier not in {version, version.partition("v")[0]} or not re.fullmatch(_VERSION, version):
        return []
    counts = Counter(row[0] for row in paper.candidates)
    found = []
    for label, caption, anchor, path in paper.candidates:
        if counts[label] != 1 or (number and number != label):
            continue
        source = _ARXIV + version
        fragment = "#" + anchor if re.fullmatch(_ANCHOR, anchor) else ""
        try:
            found.append(Figure(label, caption, source + fragment, urljoin(source, path)))
        except ValueError:
            continue
        if len(found) == 5:
            break
    return found
