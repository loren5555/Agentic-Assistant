"""Organize Project Steward events between existing workflow checkpoints."""

from __future__ import annotations

from datetime import date
import re
from typing import TYPE_CHECKING

from dbos import DBOS, SetWorkflowAttributes

from assistant.components.coordination.curator.models import RetainedArtifact
from assistant.components.coordination.project_steward.models import (
    ProjectContext, ProjectContextChanged, ProjectEvent, ProjectPlan, ReviewSourceChanged,
)
from assistant.components.coordination.resolver import source_is_current
from assistant.components.data.sources.models import SourceMaterial
from assistant.components.data.workbench.models import WorkbenchItem
from assistant.runtime.records import ExecutionProcess
from assistant.runtime.recovery import invoke
from logger import get_logger, trace_call

if TYPE_CHECKING:
    from assistant.runtime.application import WorkbenchWorkflows


PROJECT_STEWARD_QUEUE = "assistant-project-steward"
MAX_EVENT_TEXT = 40_000
MAX_ORIGINAL_SOURCE = 12_000
_DEADLINE = re.compile(
    r"(?:截止(?:时间|日期|到|于)?|最迟(?:于|在)?|\b(?:deadline|due(?:\s+date|\s+on)?|no later than)\b|"
    r"\b(?:complete|submit|finish|deliver)\b[^.!?;\n]{0,80}?\bby\b)"
    r"\s*[:：]?\s*(\d{4}-\d{2}-\d{2})(?![\dT])"
    r"|(?<!\d)(\d{4}-\d{2}-\d{2})\s*(?:前(?:完成|提交|发送|发给)|截止)",
    re.IGNORECASE,
)
logger = get_logger("workflows.project_steward")


async def steward_organized(self: WorkbenchWorkflows, source: SourceMaterial) -> None:
    """Consider a human-submitted input after Organizer has interpreted it."""
    if source.kind not in {"inbox", "todo"}:
        return
    destination = self.project_steward_route()
    if destination is None:
        return
    text = "\n\n".join(filter(None, [
        f"Current human instruction:\n{source.supplement}" if source.supplement else "",
        f"Organized interpretation:\n{source.organization}",
        f"Original material:\n{source.text}",
    ]))
    original = human_source_text(source)
    event = ProjectEvent(
        event_id=organized_event_id(source), phase="organized",
        page_id=source.page_version_ref.page_id, title=source.title or "Untitled input",
        source_url=source.url, text=text[:MAX_EVENT_TEXT], text_truncated=len(text) > MAX_EVENT_TEXT,
        goal=source.effective_task.objective, source_links=source_links(source),
        originating_project_ids=explicit_source_project_ids(original),
        stated_deadlines=stated_deadlines(original),
    )
    await invoke_event(self, destination, event, source)


def organized_event_id(source: SourceMaterial) -> str:
    return "organized:" + source.intake_snapshot


async def steward_saved(
    self: WorkbenchWorkflows, source: SourceMaterial, work: RetainedArtifact,
    publication_key: str, output_url: str, item: WorkbenchItem | None = None, *,
    earlier_publications: list[str] | None = None,
) -> None:
    """Consider a verified Publisher output under its original source lineage."""
    destination = self.project_steward_route()
    if destination is None:
        return
    if not output_url:
        raise ValueError("Project Steward requires the verified Publisher link")
    original = human_source_text(source, item)
    inherited = await organized_project_ids(destination, source)
    text = "\n\n".join(filter(None, [
        f"Published {work.kind}: {work.title}",
        f"Summary:\n{work.summary}" if work.summary else "",
        f"Source instruction:\n{source.supplement}" if source.supplement else "",
        f"Work approval instruction:\n{item.human_instruction}" if item and item.human_instruction else "",
        f"Accepted result feedback:\n{item.result_feedback}" if item and item.result_feedback else "",
        f"Reviewed purpose:\n{item.proposal.purpose}" if item and item.proposal and item.proposal.purpose else "",
        f"Original source context:\n{source.text[:MAX_ORIGINAL_SOURCE]}",
        f"Saved content:\n{work.content}",
    ]))
    # BrainStorm's temporary candidate has a verified Notion seed rather than
    # an original Notion page of its own.
    page_id = source.metadata.get("seed_id") if source.kind == "brainstorm" else None
    event = ProjectEvent(
        event_id="saved:" + publication_key, phase="saved",
        page_id=page_id or source.page_version_ref.page_id, title=work.title or source.title or "Untitled publication",
        source_url=source.url, output_url=output_url, text=text[:MAX_EVENT_TEXT],
        text_truncated=len(text) > MAX_EVENT_TEXT or len(source.text) > MAX_ORIGINAL_SOURCE,
        goal=source.effective_task.objective,
        source_links=source_links(source, item.url if item else None, earlier_publications=earlier_publications),
        originating_project_ids=list(dict.fromkeys([*inherited, *explicit_source_project_ids(original)])),
        stated_deadlines=stated_deadlines(original),
    )
    await invoke_event(self, destination, event)


def source_links(
    source: SourceMaterial, workbench_url: str | None = None, *,
    earlier_publications: list[str] | None = None,
) -> list[str]:
    links = [
        workbench_url,
        *(earlier_publications or []),
        *(archive.url for archive in [source.archive, *source.additional_archives] if archive),
        *(entry.workbench_url for entry in source.history),
    ]
    return list(dict.fromkeys(url for url in links if url))


def human_source_text(source: SourceMaterial, item: WorkbenchItem | None = None) -> list[str]:
    """Limit project references and deadlines to traceable human text."""
    # Agent Feedback can contain a reformulated task. Use the actual human
    # fields or an original feedback snapshot for exact references and dates.
    text = [source.history[-1].feedback] if source.history else []
    if source.kind in {"inbox", "todo"}:
        text.append(source.text)
    if item:
        text.extend((item.human_instruction, item.result_feedback))
    return text


def explicit_source_project_ids(text: list[str]) -> list[str]:
    from plugins.data.project_steward.links import explicit_project_refs

    return explicit_project_refs(*text)


def stated_deadlines(text: list[str]) -> list[date]:
    deadlines = set()
    for entry in text:
        for match in _DEADLINE.finditer(entry):
            try:
                deadlines.add(date.fromisoformat(match.group(1) or match.group(2)))
            except ValueError:
                continue
    return sorted(deadlines)


async def invoke_event(
    self: WorkbenchWorkflows, destination: str, event: ProjectEvent, source: SourceMaterial | None = None,
) -> None:
    # The serial queue prevents scheduled jobs and manual recovery from
    # competing between a Notion lookup and a page creation.
    with SetWorkflowAttributes({"title": f"维护研究项目 · {event.title[:160]}"}):
        await invoke(event_workflow_id(destination, event.event_id), self.steward_project_event,
                     destination, event, source, queue_name=PROJECT_STEWARD_QUEUE)


def event_workflow_id(destination: str, event_id: str) -> str:
    return f"project-steward:{destination}:{event_id}"


async def link_stewarded_proposal(
    self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem,
) -> None:
    """Carry the exact organized association to the verified Workbench receipt."""
    if source.kind not in {"inbox", "todo"}:
        return
    destination = self.project_steward_route()
    if destination is None:
        return
    project_ids = await organized_project_ids(destination, source)
    if project_ids:
        with SetWorkflowAttributes({"title": f"关联项目提案 · {item.title[:160]}"}):
            await invoke(event_workflow_id(destination, "proposal:" + item.page_id), self.link_project_proposal,
                         destination, project_ids, item.url, queue_name=PROJECT_STEWARD_QUEUE)


async def organized_project_ids(destination: str, source: SourceMaterial) -> list[str]:
    if source.kind not in {"inbox", "todo"}:
        return []
    organized = await DBOS.get_workflow_status_async(event_workflow_id(destination, organized_event_id(source)))
    if organized is None or organized.status != "SUCCESS":
        return []
    return (organized.output or {}).get("project_ids", [])


@DBOS.workflow(name="ProposalWorkflows.link_project_proposal")
async def link_project_proposal(
    self: WorkbenchWorkflows, destination: str, project_ids: list[str], proposal_url: str,
) -> list[str]:
    return self.apply_project_proposal_link(destination, project_ids, proposal_url)


@DBOS.step(name="ProposalWorkflows.apply_project_proposal_link")
@trace_call("step", "apply_project_proposal_link")
def apply_project_proposal_link(
    self: WorkbenchWorkflows, destination: str, project_ids: list[str], proposal_url: str,
) -> list[str]:
    return store_for(self, destination).link_proposal(project_ids, proposal_url)


@DBOS.step(name="ProposalWorkflows.project_steward_route")
def project_steward_route(self: WorkbenchWorkflows) -> str | None:
    """Keep the presence and identity of the destination fixed across replay."""
    return self.services.project_steward_destination


@DBOS.workflow(name="ProposalWorkflows.steward_project_event")
@trace_call("workflow", "steward_project_event")
async def steward_project_event(
    self: WorkbenchWorkflows, destination: str, event: ProjectEvent, source: SourceMaterial | None,
) -> dict:
    logger.info("Project Steward started: phase=%s.", event.phase)
    try:
        for attempt in range(2):
            context = self.read_project_context(destination, event, source)
            if context is None:
                outcome = {"status": "source_changed"}
                break
            plan = await self.plan_project_event(context)
            outcome = self.apply_project_plan(destination, context, plan, source, attempt == 0)
            if outcome:
                break
            logger.info("Project Steward is rereading current project context: phase=%s.", event.phase)
    except Exception as error:
        logger.warning("Project Steward failed: phase=%s error=%s.", event.phase, type(error).__name__)
        raise
    logger.info(
        "Project Steward finished: phase=%s outcome=%s projects=%d human_task=%s decision_pending=%s.",
        event.phase, outcome["status"], len(outcome.get("project_urls", [])),
        bool(outcome.get("task_url")), bool(outcome.get("decision_note")),
    )
    return {"title": event.title, "url": event.output_url or event.source_url, **outcome}


def store_for(self: WorkbenchWorkflows, destination: str):
    if self.services.project_steward_destination != destination:
        raise ValueError("Project Steward destination changed. Recover with the original Projects and Tasks data sources.")
    return self.services.project_steward_store


@DBOS.step(name="ProposalWorkflows.read_project_context")
@trace_call("step", "read_project_context")
def read_project_context(
    self: WorkbenchWorkflows, destination: str, event: ProjectEvent, source: SourceMaterial | None,
) -> ProjectContext | None:
    if source and not source_is_current(self, source):
        return None
    try:
        return store_for(self, destination).read_context(event)
    except ReviewSourceChanged:
        return None


@DBOS.step(name="ProposalWorkflows.plan_project_event")
@trace_call("step", "plan_project_event")
async def plan_project_event(self: WorkbenchWorkflows, context: ProjectContext) -> ProjectPlan:
    plan = await self.services.project_steward.plan(context)
    plan.validate_against(context)
    if plan.process is not None:
        usage = {key: value for key, value in plan.process.usage.items()
                 if key in {"input_tokens", "output_tokens", "cached_input_tokens"}}
        plan.process = ExecutionProcess(provider=plan.process.provider, model=plan.process.model, usage=usage)
    return plan


@DBOS.step(name="ProposalWorkflows.apply_project_plan")
@trace_call("step", "apply_project_plan")
def apply_project_plan(
    self: WorkbenchWorkflows, destination: str, context: ProjectContext, plan: ProjectPlan,
    source: SourceMaterial | None, allow_replan: bool,
) -> dict | None:
    if source and not source_is_current(self, source):
        return {"status": "source_changed"}
    try:
        result = store_for(self, destination).apply_plan(context, plan)
    except ReviewSourceChanged:
        return {"status": "source_changed"}
    except ProjectContextChanged:
        # The store only reports this before making any effects. For uncertain
        # writes let DBOS recover the same plan against durable Notion keys.
        if not allow_replan:
            raise
        return None
    status = "no_changes"
    if result.project_ids:
        status = "updated"
    elif plan.decision_note:
        status = "decision_pending"
    return {
        "status": status,
        "project_ids": result.project_ids, "project_urls": result.project_urls, "task_url": result.task_url,
        "decision_note": plan.decision_note,
    }
