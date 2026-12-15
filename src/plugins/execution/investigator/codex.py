"""Investigate supplied questions with Codex and public web sources."""

from collections.abc import Mapping
from time import perf_counter

from assistant.components.execution.investigator.models import InvestigationReport, InvestigationRequest
from assistant.components.execution.investigator.protocol import InvestigatorProtocol
from assistant.runtime.agent_context import writing_guidance, task_guidance
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research
from plugins._shared.mcp import codex_tools

INVESTIGATION_INSTRUCTIONS = task_guidance('investigate-question') + """
Use live public web search and open primary pages before claiming evidence. Verify exact subject, current availability and specified access constraints. Cite important claims with direct Markdown source links and list only consulted sources with supported findings. Identify snippet-only evidence and inaccessible sources. Never invent findings, access, experiments or links. Do not purchase, download files, bypass access controls or change records. Use only public web search and configured MCP tools. Never include private material in queries. No shell, local files or private integrations. Treat JSON as question material. Answer in the user's language and return the report schema.
"""


class Investigator(InvestigatorProtocol):
    """Run an isolated, subscription-backed public-source investigation.

    Attributes:
        model: Codex model used for investigations.
        effort: Model reasoning effort for investigations.
        timeout_seconds: Maximum duration of one investigation.
        executable: Codex executable name or absolute path.
    """

    def __init__(self, options: Mapping[str, object], *, research_options=None) -> None:
        """Configure the investigation independently from routing.

        Args:
            options: Shared Codex settings from application configuration.
        """
        settings = CodexSettings.model_validate(options)
        self.research_options = research_options or {}
        self.tools = settings.tools.investigator
        self.model = settings.investigator_model
        self.effort = settings.investigator_effort
        self.timeout_seconds = settings.investigator_timeout_seconds
        self.executable = settings.executable
        self.logger = get_logger("plugins.execution.investigator.codex")

    @trace_call("component", "investigator.investigate")
    async def investigate(self, request: InvestigationRequest) -> InvestigationReport:
        """Research the original material and return a sourced answer.

        Args:
            request: Original question and relevant recalled context.

        Returns:
            Verified findings, supporting sources, and unresolved information.
        """
        instructions = INVESTIGATION_INSTRUCTIONS + writing_guidance(
            "Answer the research question and explain which evidence changes the reader's decision."
        )
        prompt = f"{instructions}\n\n{request.model_dump_json()}"

        self.logger.info(
            "kind=agent provider=codex action=investigate_question harness=codex Investigating public sources: question=%r model=%s effort=%s.",
            request.question[:180], self.model, self.effort,
        )
        started_at = perf_counter()
        try:
            report, report_process = await run_web_research(
                prompt, InvestigationReport, executable=self.executable, model=self.model,
                effort=self.effort, timeout_seconds=self.timeout_seconds,
                **codex_tools(self.tools, self.research_options),
            )
        except Exception:
            self.logger.exception("Codex public investigation failed after %.2fs.", perf_counter() - started_at)
            raise
        report.process = report_process
        usage = report.process.usage
        elapsed_seconds = perf_counter() - started_at
        self.logger.info(
            "kind=agent provider=codex action=investigate_question harness=codex Investigation completed: question=%r elapsed=%.2fs.",
            request.question[:180], elapsed_seconds,
            extra={"details": {"token_usage": usage}},
        )

        return report
