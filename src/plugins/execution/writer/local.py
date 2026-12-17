"""Write supplied evidence into a complete manuscript for workflow-owned publication.

Input origin: Curator commissions, evidence readers and the latest human instruction.
Output destination: a Manuscript returned to the calling workflow; Publisher owns storage.
The writer owns its model-client lifetime and reports the effective per-profile deadline.
"""
import asyncio
from collections.abc import Mapping
from time import monotonic

from pydantic import StrictBool, TypeAdapter
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.capabilities import NativeTool
from pydantic_ai.models.openai import OpenAIResponsesModelSettings
from pydantic_ai.native_tools import WebSearchTool
from assistant.components.execution.writer.models import Draft, Manuscript, WritingRequest
from plugins.execution.writer.composition import compose, can_illustrate
from plugins.execution.writer.guidance import manuscript_instructions
from logger import get_logger, trace_call
from plugins._shared.chatgpt import resolve_model
from plugins._shared.local.observe import run_agent


class Writer:
    """Write one work within its evidence scope and configured inference budget."""

    def __init__(self, options: Mapping[str, object], *, illustrator=None):
        """Bind shared model settings and optional paper/feed profile overrides."""
        self.options = options
        self.web_search = TypeAdapter(StrictBool).validate_python(options.get("writer_web_search", True))
        self.timeout = float(options.get("writer_timeout_seconds") or options.get("brief_timeout_seconds") or 300)
        self.illustrator = illustrator
        self.logger = get_logger("plugins.execution.writer.local")

    @trace_call("component", "writer.write")
    async def write(self, request: WritingRequest) -> Manuscript:
        """Return the commissioned manuscript without publishing or acknowledging its source."""
        return await compose(request, self._generate, self.illustrator)

    async def _generate(self, request: WritingRequest, review: str) -> Draft:
        """Use the same evidence permissions for the initial draft and any revision."""
        options = self.options
        profile = request.format if request.format in {"paper", "feed"} else "writer"
        prefix = profile + "_writer" if profile != "writer" else "writer"
        model = options.get(prefix + "_model") or options.get("writer_model") or options["proposer_model"]
        effort = options.get(prefix + "_effort") or options.get("writer_effort") or options.get("proposer_effort")
        web_search = self.web_search and request.web_search_allowed
        settings = OpenAIResponsesModelSettings()
        if effort:
            settings["openai_reasoning_effort"] = effort
        if web_search:
            settings["openai_include_web_search_sources"] = True
        agent = Agent(
            resolve_model(str(model)), output_type=NativeOutput(Draft), model_settings=settings,
            capabilities=[NativeTool(WebSearchTool())] if web_search else [],
            instructions=manuscript_instructions(request.format, illustrations=can_illustrate(request),
                                                web_search=web_search),
        )
        prompt = request.model_dump_json(exclude={"allow_web_search"}) + review
        timeout = float(options.get(prefix + "_timeout_seconds") or self.timeout)
        started = monotonic()
        self.logger.info("Writing %s: title=%r model=%s timeout=%.0fs input_characters=%d.",
                         request.format, request.title, model, timeout, len(prompt))
        try:
            async with asyncio.timeout(timeout) as deadline:
                async with agent:
                    response = await run_agent(agent, prompt, deadline=deadline)
        except TimeoutError:
            self.logger.error("Writing timed out: title=%r model=%s elapsed=%.2fs input_characters=%d. "
                              "The source remains pending; no manuscript was published.",
                              request.title, model, monotonic() - started, len(prompt))
            raise
        except Exception:
            self.logger.exception("Writing failed: title=%r model=%s elapsed=%.2fs.",
                                  request.title, model, monotonic() - started)
            raise
        result = response.output
        if result.evidence_level == "full_text" and not request.full_text_verified:
            raise ValueError("Writer claimed full-text evidence outside the supplied reading scope")
        self.logger.info("Writer draft returned: title=%r characters=%d elapsed=%.2fs.",
                         request.title, len(result.content), monotonic() - started,
                         extra={"details": {"usage": response.usage}})
        return result
