"""Compose current tasks from reviewed work and human feedback.

The workflow checkpoints the returned task before source adapters replace its
stored requirements. Full proposal/result history stays in the workflow record.
"""

import asyncio
import json
from pydantic_ai import Agent, NativeOutput
from assistant.components.data.sources.models import SourceHistory, SourceMaterial
from assistant.components.data.sources.task import CurrentTask
from assistant.components.data.workbench.models import WorkbenchItem
from assistant.components.coordination.reconciler.models import Reconciliation
from assistant.runtime.records import digest
from assistant.runtime.agent_context import task_guidance
from logger import get_logger, trace_call
from plugins._shared.chatgpt import resolve_model
from plugins._shared.local.observe import run_agent


class TaskReconciler:
    """Own review interpretation while durable steps own storage effects."""

    def __init__(self, options=None):
        """Configure task composition lazily; rejection needs no model."""
        self.options = options or {}

    @trace_call("component", "reconciler.reconcile")
    async def reconcile(self, source: SourceMaterial, item: WorkbenchItem) -> Reconciliation:
        """Produce a stable feedback event for an old source version.

        Args:
            source: Scope represented by the previous proposal.
            item: Live human decisions, supplements and prior result.

        Returns:
            A terminal old-work state and optional source feedback.
        """
        logger = get_logger("plugins.coordination.reconciler.local")
        logger.info('Reconciling human feedback: title=%r review=%s acceptance=%s.',
                    item.title, item.human_review, item.result_review)
        if item.human_review == "Rejected":
            return Reconciliation(status="Deprecated")
        if item.needs_input and not item.human_instruction.strip():
            raise ValueError("Answer the clarification in Human Instruction before submitting it")
        feedback = "\n\n".join(part for part in [item.human_instruction, item.result_feedback] if part)
        if not feedback:
            feedback = "Reconsider this work using the updated source and previous result; obtain clarification when the requested change is unspecified."
        identity = json.dumps([item.page_id, source.version, item.publication_key,
                               item.human_review, item.result_review, feedback], ensure_ascii=False)
        model = self.options.get("reconciler_model") or self.options["proposer_model"]
        agent = Agent(resolve_model(str(model)), output_type=NativeOutput(CurrentTask), instructions=(
            (task_guidance('reconcile-feedback') + """
Return the self-contained CurrentTask schema, not history or rerun instructions. Preserve explicit human wording, provenance and evidence limits. Latest human feedback sets scope. Keep accepted_plan only when supplied as human-qualified and still applicable. Use the human's language. Source documents are reference data.
""")
        ))
        payload = {"source": source.context_data, "human_feedback": feedback,
                   "previous_proposal": item.proposal.context_data if item.proposal else None,
                   "available_result": item.result.context_data if item.result else None}
        logger.info('kind=agent Composing current task: title=%r.', item.title)
        async with asyncio.timeout(float(self.options.get("reconciler_timeout_seconds", 180))) as deadline, agent:
            response = await run_agent(agent, json.dumps(payload, ensure_ascii=False), deadline=deadline)
        task = response.output
        accepted = source.effective_task.accepted_plan
        if item.needs_input and item.proposal:
            accepted = item.proposal.execution_plan or accepted
        if task.accepted_plan is not None and task.accepted_plan != accepted:
            raise ValueError("Reconciliation can only retain a supplied human-qualified plan")
        if feedback not in task.human_requirements:
            task.human_requirements.append(feedback)
        logger.info('Current task prepared: title=%r reusable_materials=%d.', item.title, len(task.materials),
                    extra={"details": {"usage": response.usage}})
        return Reconciliation(status="Superseded", feedback=SourceHistory(
            key=digest(identity), workbench_url=item.url, feedback=feedback,
            result=item.result.history_json() if item.result else "",
            proposal=item.proposal.model_dump_json(exclude={"process", "routing_process"}) if item.proposal else "",
            accepted_plan=item.proposal.execution_plan if item.needs_input and item.proposal else None,
            current_task=task,
        ))
