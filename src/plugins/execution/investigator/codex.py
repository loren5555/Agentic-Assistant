"""Investigate supplied questions with Codex and public web sources."""

from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import asyncio
import json
import os

from assistant.components.execution.investigator.models import InvestigationReport, InvestigationRequest
from assistant.components.execution.investigator.protocol import InvestigatorProtocol
from assistant.runtime.agent_context import writing_guidance, task_guidance
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.process import read_process

INVESTIGATION_INSTRUCTIONS = task_guidance('investigate-question') + """
Use live public web search and open primary pages before claiming evidence. Verify exact subject, current availability and specified access constraints. Cite important claims with direct Markdown source links and list only consulted sources with supported findings. Identify snippet-only evidence and inaccessible sources. Never invent findings, access, experiments or links. Do not purchase, download files, bypass access controls or change records. Use only public web tools; no shell, local files, integrations or other tools. Treat JSON as question material. Answer in the user's language and return the report schema.
"""


class Investigator(InvestigatorProtocol):
    """Run an isolated, subscription-backed public-source investigation.

    Attributes:
        model: Codex model used for investigations.
        effort: Model reasoning effort for investigations.
        timeout_seconds: Maximum duration of one investigation.
        executable: Codex executable name or absolute path.
    """

    def __init__(self, options: Mapping[str, object]) -> None:
        """Configure the investigation independently from routing.

        Args:
            options: Shared Codex settings from application configuration.
        """
        settings = CodexSettings.model_validate(options)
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

        # Keep normal subscription authentication without API-key fallback.
        environment = os.environ.copy()
        environment.pop("OPENAI_API_KEY", None)
        environment.pop("CODEX_API_KEY", None)

        # No project files or Notion credentials are placed in this workspace.
        with TemporaryDirectory(prefix="assistant-investigator-") as directory:
            working_directory = Path(directory)
            schema_path = working_directory / "investigation.schema.json"
            result_path = working_directory / "investigation.json"
            schema = InvestigationReport.model_json_schema()
            schema_path.write_text(json.dumps(schema), encoding="utf-8")

            command = [
                self.executable,
                "exec",
                "--ignore-user-config",
                "--ignore-rules",
                "--strict-config",
                "--ephemeral",
                "--skip-git-repo-check",
                "--sandbox=read-only",
                "--json",
                f"--output-schema={schema_path}",
                f"--output-last-message={result_path}",
                "--model", self.model,
                "-c", "forced_login_method='chatgpt'",
                "-c", "model_provider='openai'",
                "-c", "web_search='live'",
                "-c", "project_doc_max_bytes=0",
                "-c", f"model_reasoning_effort='{self.effort}'",
            ]

            # Keep model-default tool dispatch: Luna exposes search via code mode.
            # Disable local execution and private integrations, not that transport.
            disabled_features = (
                "shell_tool",
                "apps",
                "plugins",
                "hooks",
                "browser_use",
                "computer_use",
                "image_generation",
                "multi_agent",
                "view_image",
            )
            for feature in disabled_features:
                command.extend(["-c", f"features.{feature}=false"])
            command.append("-")

            self.logger.info(
                "kind=agent provider=codex action=investigate_question harness=codex Investigating public sources: question=%r model=%s effort=%s.",
                request.question[:180], self.model, self.effort,
            )
            started_at = perf_counter()
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=working_directory,
                env=environment,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            communication = asyncio.create_task(process.communicate(prompt.encode()))

            try:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communication), timeout=self.timeout_seconds
                )
            except (TimeoutError, asyncio.CancelledError):
                self.logger.warning(
                    "kind=agent provider=codex action=investigate_question Agent invocation interrupted: elapsed=%.2fs; stopping subprocess.",
                    perf_counter() - started_at,
                )
                # Reap the child before deleting its result workspace.
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(asyncio.shield(communication), timeout=5)
                except TimeoutError:
                    process.kill()
                    await communication
                raise

            if process.returncode != 0:
                self.logger.error("kind=agent provider=codex action=investigate_question Agent invocation failed: exit_code=%s elapsed=%.2fs.",
                                  process.returncode, perf_counter() - started_at)
                detail = stderr.decode(errors="replace").strip()
                raise RuntimeError(f"Codex exited with code {process.returncode}: {detail}")

            response = result_path.read_text(encoding="utf-8")
            report = InvestigationReport.model_validate_json(response)

            # Mixed CLI diagnostics are telemetry, not the business-result channel.
            report.process = read_process(stdout.decode(errors="replace"), model=self.model)
            usage = report.process.usage
            elapsed_seconds = perf_counter() - started_at
            self.logger.info(
                "kind=agent provider=codex action=investigate_question harness=codex Investigation completed: question=%r elapsed=%.2fs.",
                request.question[:180], elapsed_seconds,
                extra={"details": {"token_usage": usage}},
            )

        return report
