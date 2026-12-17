"""Author supplied evidence through Codex and return a manuscript to the workflow.

Input comes from the writing commission, human instructions and reading materials.
The returned manuscript goes through the existing review and Publisher stages.
Codex owns generation and invocation telemetry; the workflow owns publication.
"""

from collections.abc import Mapping
from time import monotonic
import asyncio

from assistant.components.execution.writer.models import Draft, Manuscript, WritingRequest
from plugins.execution.writer.composition import compose, can_illustrate
from plugins.execution.writer.guidance import manuscript_instructions
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research


class Writer:
    """Write one evidence-scoped manuscript in an isolated Codex invocation."""

    def __init__(self, options: Mapping[str, object], *, illustrator=None) -> None:
        """Read independent writing models, effort and deadline from Codex options."""
        self.settings = CodexSettings.model_validate(options)
        self.illustrator = illustrator
        self.logger = get_logger("plugins.execution.writer.codex")

    @trace_call("component", "writer.write")
    async def write(self, request: WritingRequest) -> Manuscript:
        """Return a manuscript grounded in the supplied reading and commission.

        Args:
            request: Current assignment, evidence and any existing manuscript.

        Returns:
            Publication-ready content or an explanation of missing material.
        """
        return await compose(request, self._generate, self.illustrator)

    async def _generate(self, request: WritingRequest, review: str) -> Draft:
        """Use the same evidence permissions for the initial draft and any revision."""
        settings = self.settings
        model, effort = settings.writer_model, settings.writer_effort
        if request.format == "paper":
            model = settings.paper_writer_model or model
            effort = settings.paper_writer_effort or effort
        elif request.format == "feed":
            model = settings.feed_writer_model or model
            effort = settings.feed_writer_effort or effort
        web_search = settings.writer_web_search and request.web_search_allowed
        instructions = manuscript_instructions(request.format, illustrations=can_illustrate(request),
                                                web_search=web_search)
        started = monotonic()
        self.logger.info("kind=agent provider=codex Writing %s: title=%r model=%s.",
                         request.format, request.title, model)
        try:
            result, process = await run_web_research(
                instructions + "\n\n" + request.model_dump_json(exclude={"allow_web_search"}) + review, Draft,
                executable=settings.executable, model=model, effort=effort,
                timeout_seconds=settings.writer_timeout_seconds, enable_web_search=web_search,
            )
            if result.evidence_level == "full_text" and not request.full_text_verified:
                raise ValueError("Writer claimed full-text evidence outside the supplied reading scope")
        except asyncio.CancelledError:
            self.logger.warning("Writing cancelled: title=%r elapsed=%.2fs.", request.title, monotonic() - started)
            raise
        except Exception:
            self.logger.exception("Writing failed: title=%r elapsed=%.2fs.", request.title, monotonic() - started)
            raise
        self.logger.info("Writer draft returned: title=%r characters=%d elapsed=%.2fs.",
                         request.title, len(result.content), monotonic() - started,
                         extra={"details": {"token_usage": process.usage}})
        return result
