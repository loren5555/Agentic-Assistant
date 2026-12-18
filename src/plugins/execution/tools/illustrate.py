"""Commission verified interactive figures in a single Writer MCP session."""

import asyncio
import json
from pathlib import Path

from pydantic import BaseModel

from assistant.components.execution.illustrator.models import (
    FigureId, Illustration, IllustrationRequest, RequiredText,
)
from logger import get_logger

MAX_CALLS = 4
logger = get_logger("plugins.execution.tools.illustrate")


class VerifiedFigure(BaseModel):
    """Keep the exact commission alongside its private, browser-tested document."""

    request: IllustrationRequest
    figure: Illustration

    @classmethod
    def load(cls, directory: Path, figure_id: str) -> "VerifiedFigure":
        """Accept only a verified figure from this invocation matching the body marker."""
        path = directory / f"illustration-{figure_id}.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Unverified illustration: {figure_id}")
        saved = cls.model_validate_json(path.read_bytes())
        if saved.request.id != figure_id or saved.figure.id != figure_id:
            raise ValueError(f"Mismatched illustration: {figure_id}")
        return saved


def _diagnosis(error: Exception) -> str:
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
    if isinstance(error, ValueError):
        return "HTML verification failed: check the document, controls, results and reset"
    if isinstance(error, TimeoutError):
        return "Codex or Firefox timed out"
    if isinstance(error, OSError):
        return f"CLI launch or temporary file error: {type(error).__name__}"
    return type(error).__name__


def register_tools(server, directory: Path, options: dict) -> None:
    """Serialize commissions so a successful revision replaces exactly one figure."""
    from mcp.types import CallToolResult, TextContent, ToolAnnotations
    from plugins.execution.illustrator.codex import Illustrator

    illustrator = Illustrator(options)
    lock = asyncio.Lock()
    retained = set()
    remaining = MAX_CALLS

    def failure(figure_id: str, reason: str) -> CallToolResult:
        """Report sanitized failures directly; the SDK hides exception messages."""
        logger.warning("Illustration failed: id=%s reason=%s.", figure_id, reason)
        message = f"Illustration {figure_id} failed: {reason}. Remaining calls: {remaining}."
        return CallToolResult(isError=True, content=[TextContent(text=message)])

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    async def illustrate(id: FigureId, purpose: RequiredText, instructions: RequiredText,
                         expected_observation: RequiredText, formulas_and_data: RequiredText) -> CallToolResult:
        """Generate one offline interactive figure from a self-contained commission.

        Include the reader's question, interaction, parameter ranges, units, formulas,
        data provenance and checkable expected observations. Reuse an id to revise.
        Returns a body marker, observed states and operating notes, never the HTML.
        """
        nonlocal remaining
        async with lock:
            if remaining <= 0:
                return failure(id, "Illustration budget exhausted. Use verified figures or prose")
            remaining -= 1
            if id not in retained and len(retained) >= 2:
                return failure(id, "At most two illustrations. Reuse an existing id to revise")
            request = IllustrationRequest(
                id=id, purpose=purpose, expected_observation=expected_observation,
                instructions=f"{instructions}\n公式与数据\n{formulas_and_data}",
            )
            logger.info("Illustration started: id=%s remaining=%d.", id, remaining)
            try:
                figure = await illustrator.commission(request)
                if figure.id != id:
                    raise ValueError("Illustrator returned the wrong figure id")
                verified = VerifiedFigure(request=request, figure=figure)
                target = directory / f"illustration-{id}.json"
                temporary = target.with_suffix(".tmp")
                temporary.write_text(verified.model_dump_json(), encoding="utf-8")
                temporary.replace(target)
                retained.add(id)
            except asyncio.CancelledError:
                logger.warning("Illustration cancelled: id=%s.", id)
                raise
            except Exception as error:
                # Avoid returning CLI diagnostics, model HTML or private paths over MCP.
                return failure(id, _diagnosis(error))
            logger.info("Illustration completed and verified: id=%s.", id)
            result = {"marker": "{{illustration:" + id + "}}", "verification": figure.verification[:2000],
                      "remaining_calls": remaining}
            return CallToolResult(content=[TextContent(text=json.dumps(result, ensure_ascii=False))],
                                  structuredContent=result)
