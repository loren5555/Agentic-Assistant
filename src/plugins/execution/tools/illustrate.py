"""Commission verified figures in a single Writer MCP session."""

import asyncio
import json
from pathlib import Path
from secrets import token_hex
from typing import Literal

from assistant.components.execution.illustrator.models import (
    MAX_ILLUSTRATION_CALLS, MAX_ILLUSTRATIONS, IllustrationRequest, decode_preview_png,
)
from logger import get_logger
from .attachments import Attachment, AttachmentError, VerifiedFigure, prepare

MAX_CALLS = MAX_ILLUSTRATION_CALLS
_CALLS_FILE = "illustration-calls.json"
logger = get_logger("plugins.execution.tools.illustrate")


def call_outcomes(directory: Path) -> list[str]:
    """Return one sanitized failure or an empty success string per invocation."""
    path = directory / _CALLS_FILE
    if not path.exists():
        return []
    outcomes = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(outcomes, list) or not all(isinstance(value, str) for value in outcomes):
        raise ValueError("Invalid illustration call record")
    return outcomes


def commissioned_ids(directory: Path) -> list[str]:
    """List successful commissions across Writer turns, including omitted figures."""
    return sorted(path.stem.removeprefix("illustration-") for path in directory.glob("illustration-*.json")
                  if path.name != _CALLS_FILE)


def diagnosis(error: Exception) -> str:
    """Describe failed stages without exposing raw model output or command diagnostics."""
    from playwright.async_api import Error as BrowserError
    from plugins._shared.codex.web import CodexResearchError

    detail = str(error).lower()
    if isinstance(error, CodexResearchError):
        if "result could not be read" in detail:
            return "Codex returned invalid HTML/operation output"
        if any(word in detail for word in ("unauthorized", "401", "sign in", "login", "authenticate")):
            return "Codex CLI authentication failed"
        if any(word in detail for word in ("rate limit", "429", "usage limit")):
            return "Codex limit reached"
        if any(word in detail for word in ("connect", "network", "dns", "proxy")):
            return "Codex network error"
        if "model" in detail and "not supported" in detail:
            return "Codex model unavailable"
        return "Codex CLI execution failed"
    if isinstance(error, BrowserError):
        if "executable doesn't exist" in detail:
            return "Firefox is not installed"
        return "Firefox could not render or exercise the figure"
    if isinstance(error, AttachmentError):
        return str(error)
    if isinstance(error, ValueError):
        return "Figure verification failed: check the format, image and any controls"
    if isinstance(error, TimeoutError):
        return "Codex or Firefox timed out"
    if isinstance(error, OSError):
        return f"CLI launch or temporary file error: {type(error).__name__}"
    return type(error).__name__


def register_tools(server, directory: Path, options: dict, *, web_search: bool = False) -> None:
    """Serialize commissions so a successful revision replaces exactly one figure."""
    from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
    from plugins.execution.illustrator.codex import Illustrator

    illustrator = Illustrator(options)
    lock = asyncio.Lock()
    # A supplementary review can add figures, but cannot overwrite the first draft.
    previous = len(commissioned_ids(directory))
    retained = set()
    outcomes = call_outcomes(directory)
    remaining = MAX_CALLS - len(outcomes)

    def record(reason: str) -> None:
        """Save only sanitized outcomes for the Writer, including failed revisions."""
        outcomes[-1] = reason
        path = directory / _CALLS_FILE
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(outcomes), encoding="utf-8")
        temporary.replace(path)

    def failure(figure_id: str, reason: str) -> CallToolResult:
        """Report sanitized failures directly; the SDK hides exception messages."""
        record(reason)
        logger.warning("Illustration failed: id=%s reason=%s.", figure_id, reason)
        message = f"Illustration {figure_id} failed: {reason}. Remaining calls: {remaining}."
        return CallToolResult(isError=True, content=[TextContent(text=message)])

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    async def illustrate(commission: str, attachments: list[Attachment] | None = None,
                         format: Literal["auto", "static", "interactive"] = "auto") -> CallToolResult:
        """Describe what the reader should understand. Prefer static unless interaction helps.

        Attach up to eight items as {kind, value, name?}. Use text, url (public
        lookup only), image (base64 PNG/JPEG), file (name plus UTF-8 text for
        CSV/TSV/JSON/MD/TXT or base64 PDF, first eight pages of text only),
        source_figure (a read_figures raster marker), or preview (one illustration
        marker to revise in place). No local paths. Up to four images, 2 MiB per
        binary, 120000 characters total text. Returns a marker, notes and PNG.
        """
        nonlocal remaining
        async with lock:
            if remaining <= 0:
                return CallToolResult(isError=True, content=[TextContent(
                    text="Illustration budget exhausted. Use verified figures or prose.",
                )])
            remaining -= 1
            outcomes.append("")
            record("制图未完成")
            if not commission.strip():
                return failure("request", "Describe what the reader should understand")
            figure_id = "f" + token_hex(4)
            try:
                materials = await prepare(attachments or [], directory, web_search=web_search)
                if materials.revision:
                    figure_id = materials.revision.id
                    if figure_id not in retained:
                        return failure(figure_id, "Use an illustration marker from this session")
                elif previous + len(retained) >= MAX_ILLUSTRATIONS:
                    return failure(figure_id, f"At most {MAX_ILLUSTRATIONS} figures. Attach a preview to revise")
                request = IllustrationRequest(
                    id=figure_id, purpose=(materials.revision.purpose if materials.revision
                                           else commission.strip().splitlines()[0][:160]),
                    instructions=commission, expected_observation="依据委托核对读者能从图中观察到的关系。",
                )
                logger.info("Illustration started: id=%s remaining=%d.", figure_id, remaining)
                figure = await illustrator.commission(
                    request, context=materials.context, format=format, images=materials.images,
                    web_search=web_search, public_urls=materials.public_urls,
                )
                if figure.id != figure_id:
                    raise ValueError("Illustrator returned the wrong figure id")
                decode_preview_png(figure.preview_png)
                verified = VerifiedFigure(request=request, figure=figure)
                result = {"marker": "{{illustration:" + figure_id + "}}", "format": figure.format,
                          "verification": figure.verification, "remaining_calls": remaining}
                response = CallToolResult(
                    content=[TextContent(text=json.dumps(result, ensure_ascii=False)),
                             ImageContent(data=figure.preview_png, mimeType="image/png")],
                    structuredContent=result,
                )
                target = directory / f"illustration-{figure_id}.json"
                temporary = target.with_suffix(".tmp")
                temporary.write_text(verified.model_dump_json(), encoding="utf-8")
                temporary.replace(target)
                retained.add(figure_id)
            except asyncio.CancelledError:
                logger.warning("Illustration cancelled: id=%s.", figure_id)
                raise
            except Exception as error:
                # Avoid returning CLI diagnostics, model HTML or private paths over MCP.
                return failure(figure_id, diagnosis(error))
            record("")
            logger.info("Illustration completed and verified: id=%s.", figure_id)
            return response
