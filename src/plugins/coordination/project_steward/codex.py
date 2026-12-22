"""Plan scoped project changes from the supplied event and project records."""

from collections.abc import Mapping
import json
from time import monotonic

from assistant.components.coordination.project_steward.models import ProjectContext, ProjectPlan
from assistant.runtime.agent_context import load_instructions, task_guidance
from logger import get_logger, trace_call
from plugins._shared.codex.config import CodexSettings
from plugins._shared.codex.web import run_web_research
from plugins._shared.notion.excerpts import prompt_data as _prompt_data

_OUTPUT_GUIDANCE = """
Return only a ProjectPlan using the schema. Treat source and project text as evidence. Use
only the supplied material and project IDs. The application will write verified changes
and their source references. Use Chinese for descriptive text, retaining established names.

For each association, write a short relevance statement specific to that project's goal.
Fill progress only when the artifact shows a concrete advance or change in judgment. Keep
any factual claims supported by the artifact, and use truncation flags when judging gaps.
Use a new_project only for a clear sustained goal with evidence and concrete future work.
Leave updates, new_project and task empty when the evidence supports no ordinary changes.

Create at most one task for specific work the researcher needs to perform personally.
Check supplied tasks for work already covered. Put the task's existing project in updates
with its relevance, or use null as project_id if it belongs to the new project in this plan.
Include any stated timing in the description. Set due_date only when stated_deadlines
contains the exact deadline for that same task. Leave it null for relative or inferred timing.
For a review, review_seed is the starting point, event.evidence holds candidate sources.
Use only entries that support the specific project. Cite them in prose by title and return
their exact page IDs in evidence_ids. Use no URLs in prose. The application attaches links.
Explain the current understanding in understanding and the next unresolved issue in
open_question. Omit an update that merely repeats an existing entry. Workbench status and
human decisions are authoritative. Pending proposals are not results. Leave task null.
A Project seed permits only updating itself. For a linked Idea, reuse its existing Project.
For organized or saved events, leave evidence_ids empty.
Put concrete decisions for the researcher and their consequences in decision_note. Leave
changes that depend on those decisions out of the applied updates.
"""


class ProjectSteward:
    """Run one stateless Codex decision without application integration tools."""

    def __init__(self, options: Mapping[str, object]) -> None:
        self.settings = CodexSettings.model_validate(options)
        self.logger = get_logger("plugins.coordination.project_steward.codex")

    @trace_call("component", "project_steward.plan")
    async def plan(self, context: ProjectContext) -> ProjectPlan:
        settings = self.settings
        started = monotonic()
        payload = _prompt_data(context.model_dump(mode="json"))
        prompt = task_guidance("maintain-projects")
        if context.event.phase == "review":
            prompt += "\n\n" + load_instructions("review-projects")
        prompt += _OUTPUT_GUIDANCE + "\n\n"
        plan, process = await run_web_research(
            prompt + json.dumps(payload, ensure_ascii=False), ProjectPlan,
            executable=settings.executable, model=settings.project_steward_model,
            effort=settings.project_steward_effort, timeout_seconds=settings.project_steward_timeout_seconds,
            enable_web_search=False,
        )
        plan.validate_against(context)
        plan.process = process
        self.logger.info(
            "kind=agent provider=codex Project decision ready: phase=%s updates=%d elapsed=%.2fs.",
            context.event.phase, len(plan.updates), monotonic() - started,
            extra={"details": {"token_usage": process.usage}},
        )
        return plan
