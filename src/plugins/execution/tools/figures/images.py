"""Check downloaded image bytes locally. Only small raster previews cross MCP."""

from base64 import b64encode
from contextlib import asynccontextmanager
from io import BytesIO
from xml.etree import ElementTree
import re

import httpx
from PIL import Image, ImageOps

from assistant.components.execution.illustrator.models import MAX_HEIGHT, MAX_PNG_BYTES, MAX_WIDTH, decode_preview_png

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


def _raster(data: bytes, mime: str) -> Image.Image:
    """Decode one frame, preserving its orientation and flattening transparency on white."""
    formats = ["PNG" if mime == "image/png" else "JPEG"]
    with Image.open(BytesIO(data), formats=formats) as image:
        if image.width * image.height > 12_000_000 or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Unsupported raster dimensions or animation")
        image.verify()
    with Image.open(BytesIO(data), formats=formats) as image:
        ImageOps.exif_transpose(image, in_place=True)
        if image.has_transparency_data:
            rgba = image.convert("RGBA")
            pixels = Image.new("RGB", image.size, "white")
            pixels.paste(rgba, mask=rgba.getchannel("A"))
        else:
            pixels = image.convert("RGB")
        pixels.info.clear()
        pixels.thumbnail((MAX_WIDTH, MAX_HEIGHT))
        return pixels


async def check_image(client: httpx.AsyncClient, url: str) -> Image.Image | bytes:
    """Return bounded pixels or verified SVG bytes for optional offline rendering."""
    mime = _TYPES[url.rsplit(".", 1)[1].lower()]
    data = await download(client, url, mime)
    if mime == "image/svg+xml":
        _check_svg(data)
        return data
    return _raster(data, mime)


def preview_jpeg(image: Image.Image) -> bytes | None:
    """Keep the small Writer preview within the MCP response budget."""
    thumbnail = image.copy()
    for side in (800, 560, 360):
        thumbnail.thumbnail((side, side))
        buffer = BytesIO()
        thumbnail.save(buffer, "JPEG", quality=75)
        if buffer.tell() <= 42 * 1024:
            return buffer.getvalue()
    return None


def cover_png(image: Image.Image) -> bytes:
    """Prefer the largest available rendition fitting the publication limits."""
    for side in (MAX_WIDTH, 960, 720):
        image.thumbnail((side, MAX_HEIGHT * side // MAX_WIDTH))
        buffer = BytesIO()
        image.save(buffer, "PNG")
        if buffer.tell() <= MAX_PNG_BYTES:
            return decode_preview_png(b64encode(buffer.getvalue()).decode("ascii"))
    raise ValueError("Oversized source figure")


@asynccontextmanager
async def svg_renderer():
    """Share one disposable, script-free Firefox page across a lookup's verified SVGs."""
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.firefox.launch(timeout=5000, firefox_user_prefs={"media.peerconnection.enabled": False})
        try:
            context = await browser.new_context(
                offline=True, java_script_enabled=False, service_workers="block", accept_downloads=False,
                viewport={"width": MAX_WIDTH, "height": MAX_HEIGHT}, color_scheme="light",
            )
            await context.route("**/*", lambda route: route.abort())
            page = await context.new_page()
            page.set_default_timeout(2000)

            async def render(data: bytes) -> Image.Image:
                """Embed only as an image, never as markup or an active document."""
                await page.set_content(
                    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
                    'img-src data:; style-src \'unsafe-inline\'">'
                    '<style>body{margin:0}img{display:block;width:100vw;max-height:100vh;object-fit:contain}</style>'
                    f'<img alt="" src="data:image/svg+xml;base64,{b64encode(data).decode("ascii")}">'
                )
                image = page.locator("img")
                return _raster(await image.screenshot(), "image/png")

            yield render
        finally:
            await browser.close()
