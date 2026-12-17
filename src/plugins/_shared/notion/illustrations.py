"""Place uploaded HTML between editable Markdown blocks and recover interrupted writes."""

from dataclasses import dataclass
from hashlib import sha256
import re
from urllib.parse import unquote, urlsplit

from assistant.components.execution.illustrator.models import Illustration
from logger import get_logger
from plugins._shared.notion.client import Client

logger = get_logger("plugins._shared.notion.illustrations")

PLACEHOLDER = re.compile(r"^\{\{illustration:([A-Za-z][A-Za-z0-9_-]{0,63})\}\}$", re.MULTILINE)
FILENAME = re.compile(r"assistant-figure-[a-f0-9]{24}-[a-f0-9]{24}\.html")


def illustration_file(url: str) -> str:
    """Identify a managed upload without persisting the expiring signature."""
    name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
    return name if FILENAME.fullmatch(name) else ""


def _digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()[:24]


@dataclass
class Figure:
    """Bind a single location to a replaceable HTML revision."""

    source: Illustration
    slot: str
    upload_id: str = ""

    @property
    def anchor(self) -> str:
        return f"交互图加载中 · {self.slot}"

    @property
    def filename(self) -> str:
        return f"assistant-figure-{self.slot}-{_digest(self.source.html)}.html"

    def upload(self, client: Client) -> None:
        """Stage the document before writing the first Markdown block."""
        if self.upload_id:
            return
        logger.info("Uploading verified HTML illustration: id=%s.", self.source.id)
        upload = client.file_uploads.create(mode="single_part", filename=self.filename, content_type="text/html")
        sent = client.file_uploads.send(file_upload_id=upload["id"],
                                        file=(self.filename, self.source.html.encode(), "text/html"))
        if sent.get("status") != "uploaded" or sent["id"] != upload["id"]:
            raise ValueError(f"Notion HTML upload incomplete: {self.source.id}")
        self.upload_id = sent["id"]

    def attach(self, client: Client, page_id: str, blocks: list[dict]) -> None:
        """Resume after a lost append or replace a previous revision in place."""
        anchors = [block for block in blocks if block["type"] == "paragraph" and
                   "".join(t["plain_text"] for t in block["paragraph"]["rich_text"]) == self.anchor]
        embeds = [block for block in blocks if block["type"] == "embed" and
                  illustration_file(block["embed"]["url"]).startswith(f"assistant-figure-{self.slot}-")]
        if len(anchors) > 1 or len(embeds) > 1 or not (anchors or embeds):
            raise ValueError(f"Missing or ambiguous illustration location: {page_id} {self.source.id}")
        if anchors:
            # A previous append may have succeeded even if Notion changed the signed URL format.
            index = blocks.index(anchors[0]) + 1
            following = blocks[index] if index < len(blocks) else {}
            if (embeds and following != embeds[0]) or (not embeds and following.get("type") == "embed"):
                raise ValueError(f"Unexpected adjacent embed during publication: {self.source.id}")
        if not embeds or illustration_file(embeds[0]["embed"]["url"]) != self.filename:
            _check_owned(client, (embeds or anchors)[0])
            self.upload(client)
            embed = {"type": "file_upload", "file_upload": {"id": self.upload_id}}
            if embeds:
                block_id = embeds[0]["id"]
                client.blocks.update(block_id=block_id, embed=embed)
            else:
                result = client.blocks.children.append(
                    block_id=page_id, position={"type": "after_block", "after_block": {"id": anchors[0]["id"]}},
                    children=[{"object": "block", "type": "embed", "embed": embed}],
                )
                block_id = result["results"][0]["id"]
            saved = client.blocks.retrieve(block_id=block_id)
            if illustration_file(saved["embed"]["url"]) != self.filename:
                raise ValueError(f"Notion HTML embed readback failed: {self.source.id}")
        if anchors:
            _check_owned(client, anchors[0])
            client.blocks.delete(block_id=anchors[0]["id"])
        logger.info("Verified HTML illustration: id=%s.", self.source.id, extra={"details": {"page": page_id}})


def _check_owned(client: Client, block: dict) -> None:
    """Refuse to remove or overwrite a paragraph or embed edited since discovery."""
    current = client.blocks.retrieve(block_id=block["id"])
    if (current.get("has_children") or current.get("in_trash") or current.get("archived")
            or current["last_edited_time"] != block["last_edited_time"]
            or current["created_by"]["id"] != current["last_edited_by"]["id"]
            or current["created_by"]["id"] != client.users.me()["id"]):
        raise ValueError(f"Illustration block changed or belongs to another author: {block['id']}")


class IllustratedArticle:
    """Keep Notion's Markdown conversion for prose, including tables and equations."""

    def __init__(self, content: str, illustrations: list[Illustration], key: str) -> None:
        self.figures = {item.id: Figure(item, _digest(f"{key}\n{item.id}")) for item in illustrations}
        ids = PLACEHOLDER.findall(content)
        if (len(ids) != len(illustrations) or len(set(ids)) != len(ids) or set(ids) != self.figures.keys()
                or "{{illustration" in PLACEHOLDER.sub("", content)
                or any(not item.verification.strip() or not item.html.strip() for item in illustrations)):
            raise ValueError("Each verified HTML illustration needs exactly one standalone placeholder")
        # Keep one blank line on each side so Notion creates a standalone paragraph.
        self.markdown = PLACEHOLDER.sub(lambda m: "\n" + self.figures[m[1]].anchor + "\n", content)

    def stage(self, client: Client) -> str:
        """Avoid publishing an incomplete article on upload failure."""
        for figure in self.figures.values():
            figure.upload(client)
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
