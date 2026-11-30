"""Write supplied evidence into a complete manuscript for workflow-owned publication.

Input origin: Curator commissions, evidence readers and the latest human instruction.
Output destination: a Manuscript returned to the calling workflow; Publisher owns storage.
The writer owns its model-client lifetime and reports the effective per-profile deadline.
"""
import asyncio
from collections.abc import Mapping
from time import monotonic

from pydantic_ai import Agent, NativeOutput
from pydantic_ai.models import infer_model
from assistant.components.execution.writer.models import Manuscript, WritingRequest
from assistant.runtime.agent_context import load_instructions, writing_guidance
from logger import get_logger, trace_call


class Writer:
    """Write one work within its evidence scope and configured inference budget."""

    def __init__(self, options: Mapping[str, object]):
        """Bind shared model settings and optional paper/feed profile overrides."""
        self.options = options
        self.timeout = float(options.get("writer_timeout_seconds") or options.get("brief_timeout_seconds") or 300)
        self.logger = get_logger("plugins.execution.writer.local")

    @trace_call("component", "writer.write")
    async def write(self, request: WritingRequest) -> Manuscript:
        """Return the commissioned manuscript without publishing or acknowledging its source."""
        options = self.options
        profile = request.format if request.format in {"paper", "feed"} else "writer"
        prefix = profile + "_writer" if profile != "writer" else "writer"
        model = options.get(prefix + "_model") or options.get("writer_model") or options["proposer_model"]
        effort = options.get(prefix + "_effort") or options.get("writer_effort") or options.get("proposer_effort")
        templates = {"paper": "write-paper", "knowledge": "write-knowledge",
                     "report": "write-report", "feed": "write-feed"}
        guidance = (load_instructions(templates[request.format]) if request.format in templates else
                    "Explain the research question, supporting findings and next steps within the commissioned scope.")
        agent = Agent(infer_model(str(model)), output_type=NativeOutput(Manuscript),
                      model_settings={"openai_reasoning_effort": effort} if effort else {},
                      instructions=writing_guidance(
                          "Deliver a self-contained Markdown manuscript grounded in the supplied materials. "
                          "Follow the commission and human instruction. Keep summary suitable for a catalog. "
                          "Set ready_to_publish=false and explain missing_material if evidence cannot support "
                          "a complete answer. Only claim full_text when full_text_verified is true.\n" + guidance))
        prompt = request.model_dump_json()
        timeout = float(options.get(prefix + "_timeout_seconds") or self.timeout)
        started = monotonic()
        self.logger.info("Writing %s: title=%r model=%s timeout=%.0fs input_characters=%d.",
                         request.format, request.title, model, timeout, len(prompt))
        try:
            async with asyncio.timeout(timeout):
                async with agent:
                    response = await agent.run(prompt)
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
        self.logger.info("Manuscript ready: title=%r characters=%d elapsed=%.2fs.",
                         request.title, len(result.content), monotonic() - started,
                         extra={"details": {"usage": response.usage}})
        return result
