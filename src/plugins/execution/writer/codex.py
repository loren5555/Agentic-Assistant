"""Author supplied evidence through Codex and return a manuscript to the workflow.

Input comes from the writing commission, human instructions and reading materials.
The returned manuscript goes through the existing review and Publisher stages.
Codex owns generation and invocation telemetry; the workflow owns publication.
"""

from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import asyncio

from pydantic import ConfigDict

from assistant.components.execution.writer.models import Draft, Manuscript, WritingRequest
from plugins.execution.writer.composition import assemble, can_illustrate
from plugins.execution.writer.guidance import manuscript_instructions
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research
from plugins._shared.mcp import codex_tools


class _Draft(Draft):
    """Reject attempts to submit HTML attachments outside the verified tool path."""

    model_config = ConfigDict(extra="forbid")


class _FeedDraft(_Draft):
    """Let the Writer choose a verified preview independently of its placement."""

    cover_marker: str = ""
    cover_reason: str = ""


class Writer:
    """Write one evidence-scoped manuscript in an isolated Codex invocation."""

    def __init__(self, options: Mapping[str, object]) -> None:
        """Read independent writing models, effort and deadline from Codex options."""
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.execution.writer.codex")

    @trace_call("component", "writer.write")
    async def write(self, request: WritingRequest) -> Manuscript:
        """Return a manuscript grounded in the supplied reading and commission.

        Args:
            request: Current assignment, evidence and any existing manuscript.

        Returns:
            Publication-ready content or an explanation of missing material.
        """
        settings = self.settings
        model, effort = settings.writer_model, settings.writer_effort
        if request.format == "paper":
            model = settings.paper_writer_model or model
            effort = settings.paper_writer_effort or effort
        elif request.format == "feed":
            model = settings.feed_writer_model or model
            effort = settings.feed_writer_effort or effort
        web_search = settings.writer_web_search and request.web_search_allowed
        sources = getattr(request, "figure_sources", []) if settings.writer_web_search else []
        tools = tuple(name for name in settings.tools.writer if can_illustrate(request)
                      and (name != "read_figures" or web_search or sources))
        instructions = manuscript_instructions(request.format, tools=tools, web_search=web_search)
        timeout = settings.writer_timeout_seconds
        options = {}
        if "read_figures" in tools and sources:
            options["figure_sources"] = sources
            instructions += "\nOnly the arXiv papers and versions in figure_sources may be checked with read_figures."
        if "illustrate" in tools:
            # The MCP timeout covers one serial call, including Firefox and cleanup.
            # Both Writer turns share a single wall-clock deadline.
            options["tool_timeout_sec"] = settings.illustrator_timeout_seconds + 45
            options["web_search"] = web_search
            timeout += settings.illustration_budget_seconds
            options["illustrator"] = settings.model_dump(include={
                "executable", "illustrator_model", "illustrator_effort", "illustrator_timeout_seconds",
            })
        started = monotonic()
        self.logger.info("kind=agent provider=codex Writing %s: title=%r model=%s tools=%s timeout=%.1fs.",
                         request.format, request.title, model, tools, timeout)
        try:
            with TemporaryDirectory(prefix="assistant-writer-") as directory:
                options["directory"] = directory
                result: Manuscript

                def validate(draft: _Draft) -> None:
                    """Reject bad references before recording success, keeping HTML out of telemetry."""
                    nonlocal result
                    if draft.evidence_level == "full_text" and not request.full_text_verified:
                        raise ValueError("Writer claimed full-text evidence outside the supplied reading scope")
                    result = assemble(draft, request, Path(directory))

                draft, process = await run_web_research(
                    instructions + "\n\n" + request.model_dump_json(exclude={"allow_web_search"}),
                    _FeedDraft if request.format == "feed" else _Draft,
                    executable=settings.executable, model=model, effort=effort,
                    timeout_seconds=timeout, enable_web_search=web_search, validate_result=validate,
                    **codex_tools(list(tools), options),
                )
                if isinstance(draft, _FeedDraft):
                    from plugins.execution.writer.feed import finish_visuals

                    result = await finish_visuals(result, draft, request, settings, options, started + timeout)
                    visuals = result.feed_visuals
                    for warning in visuals.illustration_failures + visuals.warnings:
                        self.logger.warning("Feed artwork: title=%r %s", request.title, warning)
        except asyncio.CancelledError:
            self.logger.warning("Writing cancelled: title=%r elapsed=%.2fs.", request.title, monotonic() - started)
            raise
        except Exception as error:
            self.logger.exception("Writing failed: title=%r elapsed=%.2fs reason=%s.",
                                  request.title, monotonic() - started,
                                  error if isinstance(error, ValueError) else type(error).__name__)
            raise
        self.logger.info("Writer draft returned: title=%r characters=%d elapsed=%.2fs.",
                         request.title, len(result.content), monotonic() - started,
                         extra={"details": {"token_usage": process.usage}})
        return result
