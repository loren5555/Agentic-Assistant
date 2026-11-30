"""Develop an approved planning assignment using Codex public-source research.

Workbench supplies the current task and materials. The returned execution plan
goes back for human review before an execution task is approved. Public research
may inform feasibility; planning performs no experiment or external publication.
"""

from collections.abc import Mapping
from time import monotonic
import asyncio
import json

from assistant.components.execution.planner.models import PlanningResult
from assistant.components.execution.task_worker.models import TaskRequest, TaskResult
from assistant.runtime.agent_context import writing_guidance
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research


class Planner:
    """Research prerequisites and return one concrete plan or blocking questions."""

    def __init__(self, options: Mapping[str, object]) -> None:
        """Read the Codex planning model, effort and deadline."""
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.execution.planner.codex")

    @trace_call("component", "planner.execute")
    async def execute(self, task: TaskRequest) -> TaskResult:
        """Plan the approved scope without performing the proposed operations.

        Args:
            task: Approved planning assignment with current materials and instructions.

        Returns:
            A reviewable plan or focused questions, with Codex process telemetry.
        """
        settings = self.settings
        instructions = writing_guidance(
            "Develop the concrete execution plan requested by the approved proposal. "
            "Specify objective, ordered operations, inputs, parameters, resources, budget, "
            "stop conditions and observable acceptance criteria. Use public web research "
            "to check consequential prerequisites when needed. Cite checked sources in the plan; "
            "distinguish supplied facts, retrieved evidence and assumptions. Local resources "
            "are unverified unless the supplied material establishes them. Follow current human "
            "instructions and reuse existing work. Return plan=null and focused questions when "
            "essential private inputs or user choices prevent planning; otherwise return a plan "
            "with questions=[]. Describe commands as proposed steps, without executing them. "
            "The human reviews the plan before execution. Use the user's language.", brief=True)
        started = monotonic()
        self.logger.info("kind=agent provider=codex Planning approved task: title=%r model=%s.",
                         task.proposal.title, settings.planner_model)
        try:
            output, process = await run_web_research(
                instructions + "\n\n" + json.dumps(task.context_data, ensure_ascii=False),
                PlanningResult, executable=settings.executable, model=settings.planner_model,
                effort=settings.planner_effort, timeout_seconds=settings.planner_timeout_seconds,
            )
        except asyncio.CancelledError:
            self.logger.warning("Planning cancelled: title=%r elapsed=%.2fs.", task.proposal.title, monotonic() - started)
            raise
        except Exception:
            self.logger.exception("Planning failed: title=%r elapsed=%.2fs.", task.proposal.title, monotonic() - started)
            raise
        result = TaskResult(content=output.plan.markdown() if output.plan else "\n".join(output.questions),
                            plan=output.plan, questions=output.questions, process=process)
        self.logger.info("Planning completed: title=%r plan_ready=%s questions=%d elapsed=%.2fs.",
                         task.proposal.title, output.plan is not None, len(output.questions), monotonic() - started,
                         extra={"details": {"token_usage": process.usage}})
        return result
