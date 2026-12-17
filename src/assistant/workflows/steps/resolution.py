"""Retain unfinished work and route human conflict decisions back to its owner.

The intake and review workflows save remaining assignments, previously confirmed
receipts and any completed execution result beside the resolution card. A later
Workbench pass consumes that continuation without invoking the original worker.
"""

from difflib import unified_diff

from dbos import DBOS
from pydantic import BaseModel, Field
from assistant.components.coordination.curator.models import RetainedArtifact
from assistant.components.coordination.proposer.models import Proposal
from assistant.components.coordination.resolver import VersionConflict
from assistant.components.data.sources.models import SourceMaterial, SourceArchive
from assistant.components.data.workbench.models import WorkbenchItem
from assistant.components.execution.task_worker.models import TaskResult
from assistant.runtime.records import digest
from assistant.workflows.steps.project_steward import link_stewarded_proposal, steward_saved
from assistant.components.coordination.proposer.review import concise
from assistant.workflows.steps.proposal_review import write_proposal
from logger import get_logger

logger = get_logger("workflows.resolution")


class PendingWork(BaseModel):
    work: RetainedArtifact | None = None
    remaining: list[RetainedArtifact] = Field(default_factory=list)
    archives: list[SourceArchive] = Field(default_factory=list)
    position: int = 0
    publication: str = ""
    propose: bool = True
    origin: WorkbenchItem | None = None
    result: TaskResult | None = None
    needs_destination: bool = False


@DBOS.step(name="ProposalWorkflows.source_matches")
def source_matches(self, source):
    from assistant.components.coordination.resolver import source_is_current
    return source_is_current(self, source)


@DBOS.step(name="ProposalWorkflows.resolve_source_change")
async def resolve_source_change(self, source, work):
    return await self.services.resolver.decide(source, work)


def resolution_scope(pending: PendingWork) -> str:
    """Describe the actual branches of apply_resolution without granting new approval."""
    origin = pending.origin
    if pending.needs_destination:
        return "保留原稿，重新提请确认存放位置。"
    if pending.work and not origin:
        return "按最新材料整合保留稿，继续未完成的归档。"
    fresh = "结合现有工作和最新要求重新提案，执行前另行审批。"
    if pending.work and origin and origin.curation:
        return "未补充指示且原授权与来源仍有效时继续剩余归档。否则" + fresh
    if pending.result and origin and origin.status == "Open" and origin.human_review in {"Approved", "Submit External Result"}:
        return "未补充指示且原授权与来源仍有效时提交已有结果供验收。否则" + fresh
    return fresh


def comparison(before: SourceMaterial | None, after: SourceMaterial | None) -> str:
    """Show observable source edits, keeping revision changes separate from content evidence."""
    if before is None or after is None:
        return "缺少变更前的来源快照，无法核对具体改动。" if before is None else "暂时无法读取当前来源，无法确认具体改动。"
    edits = []
    fields = [
        ("标题", before.title, after.title),
        ("补充要求", before.supplement, after.supplement),
        ("任务目标", before.effective_task.objective, after.effective_task.objective),
        ("正文", before.text, after.text),
    ]
    for label, old, new in fields:
        if old != new:
            delta = list(unified_diff(old.splitlines(), new.splitlines(), n=0, lineterm=""))[2:]
            edits.append(label + "变更（− 原文，+ 现文）\n" + "\n".join(
                concise(line, 400) for line in delta[:10] if not line.startswith("@@")))
    if edits:
        return "\n\n".join(edits)
    if before.page_version_ref != after.page_version_ref:
        return "来源版本记录有变化，但可核对的标题、正文、任务目标及补充要求一致。无法据此认定研究要求改变。"
    return "核对时来源版本没有变化，未发现标题、正文、任务目标或补充要求的改动。"


def conflict_materials(self, source, previous, pending: PendingWork, reason: str) -> dict:
    """Read current evidence for review only, keeping the saved continuation untouched."""
    if previous is not None and previous is not source:
        # Intake has already read the new source immediately after the conflict.
        current = source
    else:
        try:
            current = self.read_current_source(source)
        except Exception:
            logger.warning("Current source unavailable for conflict comparison.", exc_info=True)
            current = None
    origin = pending.origin
    result = pending.result or (origin.result if origin else None)
    summary = comparison(previous, current)
    materials = {"trigger": reason, "previous_source": previous.context_data if previous else None,
                 "current_source": current.context_data if current else None,
                 "retained_work": pending.work.context_data if pending.work else None,
                 "existing_result": result.context_data if result else None,
                 "published": [entry.model_dump() for entry in pending.archives]}
    if origin:
        fields = {"status", "human_review", "human_instruction", "result_review", "result_feedback", "title"}
        materials["review_at_conflict"] = origin.model_dump(include=fields)
        materials["original_request"] = origin.proposal.context_data if origin.proposal else None
        if origin.curation:
            materials["published"].extend({"url": receipt.url} for receipt in origin.curation.receipts)
        try:
            live = self.services.workbench.read_item(origin.page_id)
            materials["latest_review"] = live.model_dump(include=fields)
            labels = {"title": "任务标题", "status": "处理状态", "human_review": "审批决定",
                      "human_instruction": "补充指示", "result_review": "验收决定", "result_feedback": "验收意见"}
            changed = [f"{label}由「{concise(getattr(origin, name))}」变为「{concise(getattr(live, name))}」"
                       for name, label in labels.items() if getattr(origin, name) != getattr(live, name)]
            if changed:
                summary += "\n\n" + "。".join(changed) + "。"
            elif origin.document_fingerprint and origin.document_fingerprint != live.document_fingerprint:
                summary += "\n\n原任务页面的内容发生变化，缺少逐字对照，具体改动待核实。"
        except Exception:
            logger.warning("Current review unavailable for conflict comparison.", exc_info=True)
            summary += "\n\n暂时无法核对原任务的最新审批信息。"
    if result:
        status = "此前已验收的成果" if origin and origin.result_review == "Qualified" else "已有工作"
        summary += f"\n\n{status}：{concise(result.plan.title if result.plan else result.content)}"
        if origin and origin.result_review == "Qualified":
            summary += "。建议保留已验收的部分，核对新要求会影响哪些结论后再决定是否补做。"
    if pending.work:
        summary += f"\n\n待归档材料：{concise(pending.work.title)}。"
    if pending.needs_destination:
        summary += "原定存放位置需要重新确认。"
    if previous is None:
        summary += "原操作的发布情况未能确认，建议先查验已有产出。"
    materials["comparison"] = summary
    return materials


@DBOS.step(name="ProposalWorkflows.open_resolution")
async def open_resolution(self, key, source, pending: PendingWork, reason: str,
                          previous: SourceMaterial | None = None, *, missing_history: bool = False):
    """Save an advisory comparison alongside the original, replayable decision."""
    if previous is None and not missing_history:
        previous = source
    evidence = conflict_materials(self, source, previous, pending, reason)
    title = f"Resolve: {source.title}"
    instruction = ("Integrate the retained draft with the current material."
                   if pending.work and not pending.origin else
                   "Prepare a fresh proposal using the current requirements and retained work.")
    if pending.needs_destination:
        instruction = "Prepare a new proposal to choose a destination for the retained manuscript."
    if pending.origin and pending.result:
        instruction = ("Keep the completed result. Deliver it if its original approval still holds, "
                       "otherwise prepare a fresh proposal using the result and current requirements.")
    if pending.origin and pending.work:
        instruction = ("Resume the remaining publications if their original acceptance still holds; "
                       "otherwise propose a new scope with the retained work.")
    links = [archive.url for archive in pending.archives]
    if pending.origin:
        links.append(pending.origin.url)
        if pending.origin.curation:
            links.extend(receipt.url for receipt in pending.origin.curation.receipts)
    if links:
        reason += "\n\n" + "\n".join(dict.fromkeys(links))
    proposal = Proposal(kind="resolution", title=title, understanding=reason,
                        reason=instruction, questions=[instruction], version=source.version,
                        review_references=list(dict.fromkeys(links)), review_scope=resolution_scope(pending))
    proposal = await write_proposal(self.services, source, proposal, conflict=evidence)
    card = self.services.workbench.submit(source, proposal, DBOS.workflow_id + ":resolution")
    card.proposal = proposal
    state = {"source": source.model_dump(mode="json"), "item": card.model_dump(mode="json"),
             "pending_work": pending.model_dump(mode="json")}
    await DBOS.set_event_async("state", state)
    self.index.remember_resolution(card.page_id, source.title)
    self.index.save(key, source.intake_snapshot, DBOS.workflow_id, card.page_id, "Needs Resolution")
    logger.info("Waiting for a resolution on %s: %s", source.title, reason)
    return card.url


@DBOS.step(name="ProposalWorkflows.retire_origin")
def retire_origin(self, origin, status):
    current = self.services.workbench.read_item(origin.page_id)
    if (current.status in {"Open", "Executed"} and current.proposal_version == origin.proposal_version
            and current.publication_key == origin.publication_key):
        self.services.workbench.set_status(current, status)


@DBOS.step(name="ProposalWorkflows.finish_resolution")
def finish_resolution(self, card, status, key, source):
    current = self.services.workbench.read_item(card.page_id)
    if current.status != status:
        self.services.workbench.set_status(current, status)
    # A fresh proposal may already own this source pointer.
    self.index.close_if_current(key, card.page_id, status)


async def draft_current(self, key, source):
    try:
        proposal = await self.draft(source, self.recall_memory("proposer")["instructions"])
        proposal = await self.select_action(source, proposal)
        item = self.publish_proposal(source, proposal)
    except VersionConflict as exc:
        return await self.open_resolution(key, source, PendingWork(archives=list(filter(None, [source.archive, *source.additional_archives]))), str(exc))
    await link_stewarded_proposal(self, source, item)
    await self.save_checkpoint(key, source, item)
    self.acknowledge(source)
    return item.url


@DBOS.workflow(name="ProposalWorkflows.apply_resolution")
async def apply_resolution(self, key, state, decision):
    source = SourceMaterial.model_validate(state["source"])
    card = self.read_review(decision)
    if card.human_review != decision.human_review or card.page_version_ref != decision.page_version_ref:
        return card.url
    pending = PendingWork.model_validate(state["pending_work"])
    if card.status in {"Finished", "Deprecated"}:
        self.finish_resolution(card, card.status, key, source)
        return card.url
    if card.human_review == "Rejected":
        if pending.origin:
            self.retire_origin(pending.origin, "Deprecated")
        self.acknowledge(source)
        self.finish_resolution(card, "Deprecated", key, source)
        return card.url
    if card.human_review != "Resolve" or card.status != "Needs Resolution":
        return card.url
    current = self.read_source(source)
    instruction = card.human_instruction or card.proposal.reason
    current = current.model_copy(update={"supplement": "\n\n".join(filter(None, [current.supplement, instruction]))})
    if pending.archives:
        current.archive, *current.additional_archives = pending.archives
    if pending.origin and not pending.needs_destination and not card.human_instruction.strip() and await resume_reviewed_work(
            self, key, source, pending):
        self.finish_resolution(card, "Finished", key, source)
        return pending.origin.url
    if pending.work and not pending.origin and not pending.needs_destination:
        from assistant.workflows.steps.submit_proposal import complete_archives
        # Retain the saved interpretation and use the newest source and target for writing.
        current.organization = source.organization
        url = await complete_archives(self, key, current, pending, refresh=True)
    else:
        if pending.result:
            current.organization = "Existing result, completed under the previous approval:\n" + pending.result.history_json()
        if pending.work:
            current.organization += "\nRetained manuscript:\n" + pending.work.content
        if pending.origin:
            current.organization += "\nPrevious Workbench record: " + pending.origin.url
            if pending.origin.proposal:
                current.organization += "\nOriginal approved scope:\n" + pending.origin.proposal.scope_json()
            if pending.origin.curation:
                current.organization += "\nAlready published:\n" + "\n".join(
                    receipt.url for receipt in pending.origin.curation.receipts)
        url = await draft_current(self, key, current)
        if pending.origin:
            self.retire_origin(pending.origin, "Superseded")
    self.finish_resolution(card, "Finished", key, source)
    return url or card.url


async def resume_reviewed_work(self, key, source, pending):
    """Apply retained effects only under their original approval, without running the worker."""
    saved = pending.origin
    live = self.read_review(saved)
    fields = ("human_review", "result_review", "selected_action_id", "proposal_version",
              "status", "human_instruction", "result_feedback", "publication_key")
    if saved.page_version_ref != live.page_version_ref or any(getattr(saved, field) != getattr(live, field) for field in fields):
        return False
    if not self.source_matches(source):
        return False
    try:
        if pending.work and saved.curation:
            decision = saved.curation
            for position in range(len(decision.receipts), len(decision.artifacts)):
                assignment = decision.artifacts[position]
                # Writer integrates against the latest authorized target.
                assignment = assignment.model_copy(update={"target_revision": "", "target_version": None})
                work = await self.write_manuscript(source, assignment, live, False)
                publication = f"{live.page_id}:{live.proposal.version}:{live.publication_key}:{position}:{work.kind}"
                receipt = self.publish_artifact(source, live, work, digest(publication))
                await steward_saved(self, source, work, receipt.key, receipt.url, live,
                                    earlier_publications=[entry.url for entry in decision.receipts])
                decision.artifacts[position] = work
                decision.receipts.append(receipt)
            live.curation = decision
            self.close_item(source, live, "Archived")
            live.status = "Archived"
        elif pending.result and live.status == "Open" and live.human_review in {"Approved", "Submit External Result"}:
            live = self.save_result(source, live, pending.result)
        else:
            return False
    except VersionConflict:
        return False
    await self.save_checkpoint(key, source, live)
    return True


def retained_intake(steps, current):
    """Import a manuscript only from a confirmed pre-write source-check failure."""
    failed = [step for step in steps if step["error"] is not None]
    if len(failed) != 1 or failed[0]["function_name"] != "ProposalWorkflows.publish_manuscript":
        return None
    error = failed[0]["error"]
    if not isinstance(error, ValueError) or not str(error).startswith("Source changed before publication:"):
        return None
    outputs = {step["function_name"]: step["output"] for step in steps if step["output"] is not None}
    saved = outputs.get("ProposalWorkflows.organize_source")
    work = outputs.get("ProposalWorkflows.write_manuscript")
    commission = outputs.get("ProposalWorkflows.commission_source")
    if not (isinstance(saved, SourceMaterial) and isinstance(work, RetainedArtifact)
            and saved.page_version_ref == current.page_version_ref and commission):
        return None
    # Older multi-output runs can contain interleaved metadata-only works and
    # published receipts. Let the operator inspect ambiguous histories.
    if len(commission.artifacts) != 1 or any(step["function_name"] == "ProposalWorkflows.publish_manuscript"
                                              and step["error"] is None for step in steps):
        return None
    from assistant.components.coordination.organizer.models import OrganizedInformation
    organized = OrganizedInformation.model_validate_json(saved.organization)
    return saved, PendingWork(work=work, propose=organized.worth_proposing or saved.effective_task.accepted_plan is not None)


@DBOS.workflow(name="ProposalWorkflows.publish_retained_intake")
async def publish_retained_intake(self, key, source, pending):
    from assistant.workflows.steps.submit_proposal import complete_archives
    return await complete_archives(self, key, source, pending)


@DBOS.workflow(name="ProposalWorkflows.inspect_old_intake")
async def inspect_old_intake(self, key, source, operation):
    reason = (f"The unfinished operation {operation} used an older application version. "
              "Its publication history could not be confirmed. Inspect the existing outputs before continuing.")
    return await self.open_resolution(key, source, PendingWork(), reason, missing_history=True)
