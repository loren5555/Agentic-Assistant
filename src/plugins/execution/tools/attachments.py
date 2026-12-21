"""Prepare untrusted Writer materials without granting access to local files."""

import asyncio
from base64 import b64decode
from dataclasses import dataclass
from io import BytesIO
from ipaddress import ip_address
import json
from pathlib import Path
import re
from typing import Literal

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from assistant.components.execution.illustrator.models import Illustration, IllustrationRequest, decode_preview_png
from .figures import load_source

_MAX_BYTES = 2 * 1024 * 1024
_MAX_TEXT = 120_000


class Attachment(BaseModel):
    """Inline material or a marker issued during this Writer invocation."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["text", "url", "image", "file", "source_figure", "preview"]
    value: str = Field(min_length=1, max_length=4 * ((_MAX_BYTES + 2) // 3),
                       description="Text, public URL, base64 PNG/JPEG/PDF, UTF-8 file text or exact marker.")
    name: str = Field(default="", max_length=128, description="Plain filename with extension for file.")


class VerifiedFigure(BaseModel):
    """Keep the commission and its verified result together for selection or revision."""

    request: IllustrationRequest
    figure: Illustration

    @classmethod
    def load(cls, directory: Path, figure_id: str) -> "VerifiedFigure":
        """Accept only a verified figure from this invocation matching the body marker."""
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", figure_id):
            raise ValueError("Invalid illustration id")
        path = directory / f"illustration-{figure_id}.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Unverified illustration: {figure_id}")
        saved = cls.model_validate_json(path.read_bytes())
        if saved.request.id != figure_id or saved.figure.id != figure_id:
            raise ValueError(f"Mismatched illustration: {figure_id}")
        return saved


class AttachmentError(ValueError):
    """Report an actionable input error without echoing any supplied material."""


@dataclass(frozen=True)
class Materials:
    """Separate public links from evidence that must stay out of search queries."""

    context: str
    images: tuple[bytes, ...]
    public_urls: tuple[str, ...]
    revision: IllustrationRequest | None


def _public_url(value: str) -> str:
    """Restrict hosted lookup hints to public HTTP(S) links, never fetch them here."""
    try:
        url = HttpUrl(value)
        host = (url.host or "").strip("[]").rstrip(".")
        if url.username or url.password or url.port not in {80, 443}:
            raise ValueError
        try:
            address = ip_address(host)
        except ValueError:
            if "." not in host or host.endswith((".localhost", ".local", ".internal", ".lan", ".home")):
                raise ValueError
        else:
            if not address.is_global or address.is_multicast:
                raise ValueError
    except ValueError:
        raise AttachmentError("Use a public HTTP(S) URL without credentials") from None
    return str(url)


def _binary(value: str) -> bytes:
    """Bound the decoded size even when base64 padding is omitted or malformed."""
    try:
        data = b64decode(value, validate=True)
    except ValueError:
        raise AttachmentError("Use plain base64 for binary attachments") from None
    if not data or len(data) > _MAX_BYTES:
        raise AttachmentError("Binary attachments must be nonempty and at most 2 MiB each")
    return data


def _png(data: bytes) -> bytes:
    """Decode a single bounded raster and strip metadata before forwarding pixels."""
    try:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > 12_000_000 or getattr(image, "n_frames", 1) != 1:
                raise AttachmentError("Use a single PNG/JPEG frame up to 12 megapixels")
            image.thumbnail((1600, 1600))
            pixels = ImageOps.exif_transpose(image).convert("RGBA")
            pixels.info.clear()
            buffer = BytesIO()
            pixels.save(buffer, "PNG")
            return buffer.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError):
        raise AttachmentError("Supply a valid PNG or JPEG image") from None


async def _pdf_text(data: bytes) -> str:
    """Extract a short PDF excerpt through bounded pipes, without opening user paths."""
    if not data.startswith(b"%PDF-"):
        raise AttachmentError("Expected an inline PDF")
    try:
        process = await asyncio.create_subprocess_exec(
            "pdftotext", "-f", "1", "-l", "8", "-enc", "UTF-8", "-", "-",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"},
        )
    except FileNotFoundError:
        raise AttachmentError("pdftotext unavailable; attach excerpts or screenshots") from None
    try:
        async with asyncio.timeout(5):
            process.stdin.write(data)
            process.stdin.close()
            try:
                await process.stdout.readexactly(4 * _MAX_TEXT + 1)
            except asyncio.IncompleteReadError as end:
                text = end.partial.decode("utf-8").strip()
            else:
                raise AttachmentError("PDF text too long; attach excerpts")
            if await process.wait() or not text:
                raise AttachmentError("No readable PDF text; attach excerpts or screenshots")
            return text
    except TimeoutError:
        raise AttachmentError("PDF extraction timed out; attach excerpts") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()


async def prepare(attachments: list[Attachment], directory: Path, *, web_search: bool) -> Materials:
    """Resolve only exact session markers and explicitly supplied inline data."""
    if len(attachments) > 8:
        raise AttachmentError("Attach at most eight items")
    records, images, links = [], [], []
    revision = None
    for item in attachments:
        kind, value, name = item.kind, item.value, item.name
        if not value.strip() or re.search(r"[/\\:\x00-\x1f]", name):
            raise AttachmentError("Supply nonempty content and plain filenames without paths")
        record = {"kind": kind, "name": name}
        if kind == "url":
            if not web_search:
                raise AttachmentError("Public lookup disabled; attach source excerpts instead")
            links.append(_public_url(value))
            continue
        if kind in {"image", "source_figure", "preview"}:
            if len(images) >= 4:
                raise AttachmentError("Attach at most four images including references")
            if kind == "preview":
                match = re.fullmatch(r"\{\{illustration:([A-Za-z][A-Za-z0-9_-]{0,63})\}\}", value)
                if revision or not match:
                    raise AttachmentError("Attach one exact illustration marker to revise it")
                try:
                    saved = VerifiedFigure.load(directory, match[1])
                except ValueError:
                    raise AttachmentError("Use an illustration marker from this session") from None
                revision = saved.request
                record.update(purpose=revision.purpose, commission=revision.instructions,
                              verification=saved.figure.verification, format=saved.figure.format)
                images.append(decode_preview_png(saved.figure.preview_png))
            elif kind == "source_figure":
                match = re.fullmatch(r"\{\{source_figure:([0-9a-f]{20})\}\}", value)
                if not match:
                    raise AttachmentError("Use the exact source figure marker")
                path = directory / f"source-{match[1]}.jpg"
                if path.is_symlink() or not path.is_file():
                    raise AttachmentError("No raster preview for this source figure in this session")
                figure = load_source(directory, match[1])
                record.update(source=figure.source_url, number=figure.number, caption=figure.caption)
                images.append(_png(path.read_bytes()))
            else:
                images.append(_png(_binary(value)))
            record["image_number"] = len(images)
        elif kind == "file" and name.lower().endswith(".pdf"):
            record["pages"] = "1–8 (text only)"
            record["text"] = await _pdf_text(_binary(value))
        elif kind == "text" or name.lower().endswith((".txt", ".md", ".csv", ".tsv", ".json")):
            if len(value) > _MAX_TEXT:
                raise AttachmentError("Attach shorter excerpts (120000 characters total including metadata)")
            record["text"] = value
        else:
            raise AttachmentError("Use a .txt, .md, .csv, .tsv, .json or .pdf filename")
        records.append(record)
    context = json.dumps(records, ensure_ascii=False) if records else ""
    if len(context) > _MAX_TEXT:
        raise AttachmentError("Attach shorter excerpts (120000 characters total including metadata)")
    return Materials(context, tuple(images), tuple(links), revision)
