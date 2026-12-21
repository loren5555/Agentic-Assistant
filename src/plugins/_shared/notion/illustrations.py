"""Publish verified figures between editable Markdown blocks and resume partial writes."""

from dataclasses import dataclass
from hashlib import sha256
import re
from urllib.parse import unquote, urlsplit

from assistant.components.execution.illustrator.models import Illustration, decode_preview_png
from assistant.components.execution.writer.models import FeedVisuals
from assistant.components.recommendations.discovery.source_policy import is_public_web_url
from logger import get_logger
from plugins._shared.notion.client import Client

logger = get_logger("plugins._shared.notion.illustrations")

PLACEHOLDER = re.compile(r"^\{\{illustration:([A-Za-z][A-Za-z0-9_-]{0,63})\}\}$", re.MULTILINE)
FILENAME = re.compile(r"assistant-figure-[a-f0-9]{24}-[a-f0-9]{24}\.(?:html|png)")


def illustration_file(url: str) -> str:
    """Identify a managed upload without persisting the expiring signature."""
    name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
    return name if FILENAME.fullmatch(name) else ""


def block_illustration(block: dict) -> str:
    """Read the stable filename of a managed embed or Notion-hosted image."""
    if block["type"] == "embed":
        name = illustration_file(block["embed"].get("url", ""))
        return name if name.endswith(".html") else ""
    if block["type"] == "image":
        name = illustration_file(block["image"].get("file", {}).get("url", ""))
        return name if name.endswith(".png") else ""
    return ""


@dataclass
class Upload:
    """Reuse the same staged PNG for an image block and a Feed cover."""

    slot: str
    data: bytes
    extension: str
    upload_id: str = ""

    @property
    def filename(self) -> str:
        """Preserve the original slot and HTML revision naming convention."""
        digest = sha256(self.data).hexdigest()[:24]
        return f"assistant-figure-{self.slot}-{digest}.{self.extension}"

    def stage(self, client: Client) -> dict:
        """Return a Notion attachment only after the upload is confirmed."""
        if not self.upload_id:
            mime = "image/png" if self.extension == "png" else "text/html"
            logger.info("Uploading verified illustration: slot=%s type=%s.", self.slot, mime)
            upload = client.file_uploads.create(mode="single_part", filename=self.filename, content_type=mime)
            sent = client.file_uploads.send(file_upload_id=upload["id"], file=(self.filename, self.data, mime))
            if sent.get("status") != "uploaded" or sent["id"] != upload["id"]:
                raise ValueError(f"Notion illustration upload incomplete: {self.slot}")
            self.upload_id = sent["id"]
        return {"type": "file_upload", "file_upload": {"id": self.upload_id}}


class Figure:
    """Bind the selected figure and its optional Feed preview to a manuscript slot."""

    def __init__(self, source: Illustration, slot: str) -> None:
        """Check both assets before allowing any article writes, including on recovery."""
        self.id = source.id
        self.slot = slot
        if not source.verification.strip():
            raise ValueError(f"Unverified illustration: {self.id}")
        preview = getattr(source, "preview_png", "")
        self.preview = Upload(slot, decode_preview_png(preview), "png") if preview else None
        kind = getattr(source, "format", "interactive")
        if kind == "static" and self.preview and not source.html:
            self.block_type = "image"
            self.body = self.preview
            self.anchor = f"静态图加载中 · {slot}"
        elif kind == "interactive" and source.html.strip():
            self.block_type = "embed"
            self.body = Upload(slot, source.html.encode(), "html")
            self.anchor = f"交互图加载中 · {slot}"
        else:
            raise ValueError(f"Incomplete or conflicting illustration: {self.id}")

    def attach(self, client: Client, page_id: str, blocks: list[dict]) -> None:
        """Resume after a lost append or replace a previous revision in place."""
        anchors = [block for block in blocks if block["type"] == "paragraph" and
                   "".join(t["plain_text"] for t in block["paragraph"]["rich_text"]) == self.anchor]
        matches = [block for block in blocks if block_illustration(block).startswith(f"assistant-figure-{self.slot}-")]
        # Notion cannot change a block's type. Use the old block as the insertion
        # anchor until its replacement is read back, even after a lost acknowledgement.
        anchors.extend(block for block in matches if block["type"] != self.block_type)
        placed = [block for block in matches if block["type"] == self.block_type]
        if len(anchors) > 1 or len(placed) > 1 or not (anchors or placed):
            raise ValueError(f"Missing or ambiguous illustration location: {page_id} {self.id}")
        if anchors:
            index = blocks.index(anchors[0]) + 1
            following = blocks[index] if index < len(blocks) else {}
            # An external source figure is never an unacknowledged local upload.
            external = following.get("image", {}).get("type") == "external"
            if (placed and following != placed[0]) or (
                    not placed and following.get("type") == self.block_type
                    and not external and not block_illustration(following)):
                raise ValueError(f"Unexpected adjacent illustration during publication: {self.id}")
        if not placed or block_illustration(placed[0]) != self.body.filename:
            _check_owned(client, (placed or anchors)[0])
            attachment = {self.block_type: self.body.stage(client)}
            if placed:
                block_id = placed[0]["id"]
                client.blocks.update(block_id=block_id, **attachment)
            else:
                result = client.blocks.children.append(
                    block_id=page_id, position={"type": "after_block", "after_block": {"id": anchors[0]["id"]}},
                    children=[{"object": "block", "type": self.block_type, **attachment}],
                )
                block_id = result["results"][0]["id"]
            saved = client.blocks.retrieve(block_id=block_id)
            if block_illustration(saved) != self.body.filename:
                raise ValueError(f"Notion illustration readback failed: {self.id}")
        if anchors:
            _check_owned(client, anchors[0])
            client.blocks.delete(block_id=anchors[0]["id"])
        logger.info("Verified illustration: id=%s block=%s.", self.id, self.block_type,
                    extra={"details": {"page": page_id}})


def _check_owned(client: Client, block: dict) -> None:
    """Refuse to remove or overwrite a block edited since discovery."""
    current = client.blocks.retrieve(block_id=block["id"])
    if (current.get("has_children") or current.get("in_trash") or current.get("archived")
            or current["last_edited_time"] != block["last_edited_time"]
            or current["created_by"]["id"] != current["last_edited_by"]["id"]
            or current["created_by"]["id"] != client.users.me()["id"]):
        raise ValueError(f"Illustration block changed or belongs to another author: {block['id']}")


class IllustratedArticle:
    """Keep Notion's Markdown conversion for prose, including tables and equations."""

    def __init__(self, content: str, illustrations: list[Illustration], key: str) -> None:
        """Order figures by their unique standalone references in the final manuscript."""
        selected = {item.id: item for item in illustrations}
        ids = PLACEHOLDER.findall(content)
        if (len(ids) != len(illustrations) or len(set(ids)) != len(ids) or set(ids) != selected.keys()
                or re.search(r"\{\{\s*(?:illustration|source_figure)", PLACEHOLDER.sub("", content), re.I)):
            raise ValueError("Each verified illustration needs exactly one standalone placeholder")
        self.figures = {name: Figure(selected[name], sha256(f"{key}\n{name}".encode()).hexdigest()[:24])
                        for name in ids}
        # Keep one blank line on each side so Notion creates a standalone paragraph.
        self.markdown = PLACEHOLDER.sub(lambda m: "\n" + self.figures[m[1]].anchor + "\n", content)

    def stage(self, client: Client) -> str:
        """Avoid publishing an incomplete article on upload failure."""
        for figure in self.figures.values():
            figure.body.stage(client)
        return self.markdown

    def complete(self, client: Client, page_id: str) -> None:
        """Find anchors and uploaded files across the complete top-level page."""
        if not self.figures:
            return
        blocks = []
        cursor = None
        while True:
            response = client.blocks.children.list(block_id=page_id, start_cursor=cursor, page_size=100)
            blocks.extend(response["results"])
            if not response["has_more"]:
                break
            cursor = response["next_cursor"]
        for figure in self.figures.values():
            figure.attach(client, page_id, blocks)

    def feed_cover(self, selection: FeedVisuals | None, key: str) -> Upload | None:
        """Resolve the Writer's choice before writing, retaining legacy preview order."""
        if selection is None:
            return next((figure.preview for figure in self.figures.values() if figure.preview), None)
        if selection.cover_id:
            figure = self.figures.get(selection.cover_id)
            if (not figure or not figure.preview or selection.cover_png or selection.cover_url
                    or selection.cover_source != ("static" if figure.block_type == "image" else "interactive")):
                raise ValueError("封面与已核验的正文插图不匹配")
            return figure.preview
        if selection.cover_png:
            if selection.cover_source == "original":
                if not is_public_web_url(selection.cover_url):
                    raise ValueError("原图封面缺少可追溯的来源链接")
            elif selection.cover_source not in {"static", "interactive"} or selection.cover_url:
                raise ValueError("独立封面来源与图片不匹配")
            slot = sha256(f"{key}\n:cover".encode()).hexdigest()[:24]
            return Upload(slot, decode_preview_png(selection.cover_png), "png")
        if selection.cover_source or selection.cover_url:
            raise ValueError("已选择封面但缺少图片")
        return None

    @staticmethod
    def fill_feed_cover(client: Client, page: dict, preview: Upload | None) -> str:
        """Verify the exact upload on retry and leave all other existing covers alone."""
        page_id = page["id"]
        if not page.get("cover") and preview:
            cover = preview.stage(client)
            # A user may have chosen a cover while the preview was uploading.
            page = client.pages.retrieve(page_id=page_id)
            if not page.get("cover"):
                client.pages.update(page_id=page_id, cover=cover)
                saved = client.pages.retrieve(page_id=page_id).get("cover") or {}
                if illustration_file(saved.get("file", {}).get("url", "")) == preview.filename:
                    return "封面已写入并读回确认"
                raise ValueError(f"Research Feed cover readback failed: {page_id}")
        if existing := page.get("cover"):
            if preview and illustration_file(existing.get("file", {}).get("url", "")) == preview.filename:
                return "已读回确认此前写入的所选封面"
            return "页面已有封面，保留原封面"
        return "封面缺失，稿件没有可用封面"
