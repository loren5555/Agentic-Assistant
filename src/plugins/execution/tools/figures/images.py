"""Check downloaded image bytes locally. Only small raster previews cross MCP."""

from io import BytesIO
from xml.etree import ElementTree
import re

import httpx

_LIMIT = 6 * 1024 * 1024
_TYPES = {"svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}


async def download(client: httpx.AsyncClient, url: str, mime: str) -> bytes:
    """Accept only bounded, successful responses of the expected type, with no redirects."""
    client.cookies.clear()
    async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}, follow_redirects=False) as response:
        headers = response.headers
        response.raise_for_status()
        if (response.status_code != 200 or headers.get("content-type", "").partition(";")[0].strip().lower() != mime
                or headers.get("content-encoding", "identity").lower() != "identity"
                or int(headers.get("content-length", 0)) > _LIMIT):
            raise ValueError("Unavailable or unsupported arXiv resource")
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > _LIMIT:
                raise ValueError("arXiv resource too large")
            data.extend(chunk)
        return bytes(data)


def _check_svg(data: bytes) -> None:
    """Check static SVG without resolving external resources, running scripts or rendering it."""
    text = data.decode("utf-8")
    if "\0" in text or "<!" in text or "<?" in text.removeprefix("<?xml "):
        raise ValueError("Unsupported SVG declaration")
    elements = {
        "svg", "g", "defs", "path", "rect", "circle", "ellipse", "polygon", "polyline", "line",
        "use", "clipPath", "mask", "symbol", "text", "tspan", "title", "desc", "linearGradient",
        "radialGradient", "stop", "pattern",
    }
    visible = False
    for index, (_, node) in enumerate(ElementTree.iterparse(BytesIO(data), events=("end",))):
        name = node.tag.removeprefix("{http://www.w3.org/2000/svg}")
        if index > 50000 or name not in elements:
            raise ValueError("Unsupported SVG element")
        if name in {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line", "text"}:
            visible = True
        for attribute, value in node.attrib.items():
            key = attribute.rpartition("}")[2].lower()
            if (key.startswith("on") or key == "base" or (key == "href" and not value.startswith("#"))
                    or re.search(r"url\s*\((?!#)|@import|javascript:|\\", value, re.I)):
                raise ValueError("Active or external SVG content")
        node.clear()
    if not visible or name != "svg":
        raise ValueError("Empty SVG")


def _raster(data: bytes, mime: str, preview: bool) -> bytes | None:
    from PIL import Image

    formats = ["PNG" if mime == "image/png" else "JPEG"]
    with Image.open(BytesIO(data), formats=formats) as image:
        if image.width * image.height > 12_000_000 or image.n_frames != 1:
            raise ValueError("Unsupported raster dimensions or animation")
        image.verify()
    with Image.open(BytesIO(data), formats=formats) as image:
        image.load()
        if preview:
            if image.has_transparency_data:
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            for side in (800, 560, 360):
                image.thumbnail((side, side))
                buffer = BytesIO()
                image.convert("RGB").save(buffer, "JPEG", quality=75)
                if buffer.tell() <= 42 * 1024:
                    return buffer.getvalue()
    return None


async def check_image(client: httpx.AsyncClient, url: str, preview: bool) -> bytes | None:
    """Verify the file extension, media type and image body before issuing any reference."""
    mime = _TYPES[url.rsplit(".", 1)[1].lower()]
    data = await download(client, url, mime)
    if mime == "image/svg+xml":
        _check_svg(data)
        return None
    return _raster(data, mime, preview)
