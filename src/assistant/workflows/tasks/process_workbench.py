"""Execute approved work and curate accepted results.

Input origin:
    Managed Workbench approvals, externally delivered reports and accepted results; feedback is collected by
    reconcile-feedback before this workflow selects executable items.
Output destination:
    Execution returns to Workbench. Accepted plans return to Proposer via source
    history and receive fresh execution approval. Other accepted outcomes pass
    through Curator, Writer and Publisher to their knowledge destinations.
Responsibility:
    Workers execute the saved, reviewed capability on one complete snapshot.
    Report-capable actions can also receive a submitted report for the same result review.
    Revision, rejection and unqualified results never invoke a worker directly;
    source re-entry belongs to Reconciler.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import asyncio
import json
from assistant.components.coordination.resolver import TargetChanged, VersionConflict, source_is_current

from dbos import DBOS

from assistant.components.data.publisher.models import PublicationReceipt
from assistant.components.coordination.curator.models import CurationDecision, RetainedArtifact
from assistant.components.data.sources.models import SourceMaterial
from assistant.components.execution.investigator.models import InvestigationRequest
from assistant.components.execution.task_worker.models import TaskRequest, TaskResult
from assistant.components.data.workbench.models import WorkbenchItem, SUBMIT_EXTERNAL_RESULT, result_publication_key
from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.execution.briefer.models import PaperReadingMetadata
from assistant.runtime.records import digest
from assistant.runtime.recovery import invoke
from assistant.workflows.steps.authoring import author
from assistant.workflows.steps.project_steward import steward_saved
from assistant.workflows.steps.receive_delivery import process_delivery
from assistant.workflows.steps.review_memory import queue_feedback
from assistant.workflows.steps.resolution import PendingWork
from logger import get_logger, trace_call

if TYPE_CHECKING:
    from assistant.runtime.application import TaskWorkflows, WorkbenchWorkflows
    from assistant.workflows.tasks.recommend_papers import RecommendationWorkflows

logger = get_logger("assistant.workflows.tasks.process_workbench")


@DBOS.workflow(name="JobWorkflows.process_workbench.v2")
@trace_call("workflow", "process_workbench")
async def process_workbench(self: TaskWorkflows) -> list[str]:
    """Reconcile feedback, then execute approved work or curate accepted results.

    Returns:
        Workbench links advanced during this pass.
    """
    urls = await self.reconcile_feedback()
    records = self.list_active()
    logger.info('Processing Workbench: active=%d.', len(records))
    for position, record in enumerate(records, 1):
        state = await DBOS.get_event_async(record["workflow_id"], "state", timeout_seconds=0)
        if state is None:
            raise RuntimeError(f"Managed work has no state: {record['workflow_id']}")
        saved = WorkbenchItem.model_validate(state["item"])
        current = self.proposals.read_review(saved)
        logger.info('Review item %d/%d: title=%r status=%s approval=%s acceptance=%s.',
                    position, len(records), current.title, current.status,
                    current.human_review, current.result_review)
        if record.get("status") == "Needs Resolution":
            if current.human_review in {"Resolve", "Rejected"}:
                operation = "resolution:" + digest(current.page_version_ref.identifier + record["workflow_id"])
                urls.append(await invoke(operation, self.proposals.apply_resolution, record["source_key"], state, current))
            continue
        if (current.human_review == SUBMIT_EXTERNAL_RESULT and saved.status == "Open"
                and current.status in {"Open", "Executed"}):
            url = await process_delivery(self, record, state, saved, current)
            if url:
                urls.append(url)
            continue
        if current.needs_input:
            logger.info('Awaiting human input: title=%r; answer in Human Instruction, then submit Human Review.', current.title)
            continue
        accepted_plan = (
            current.result is not None and current.result.action_id == "plan"
            and current.status in {"Executed", "Finished"} and current.result_review == "Qualified"
        )
        # A lost acknowledgement after closing retention resumes the original review
        # so that its durable publication receipts reach the business index.
        retained = bool(current.proposal and current.proposal.kind == "retention"
                        and current.status == "Archived" and current.human_review == "Approved")
        # Closing a result changes only its visible status. Recover the original
        # Executed decision so DBOS retains its extraction and publication receipts.
        closing_result = (
            saved.status == "Executed" and saved.result is not None
            and current.status in {"Archived", "Finished"}
            and current.result_review == "Qualified" and not accepted_plan
        )
        actionable = (
            current.status == "Open" and current.human_review == "Approved"
            or current.status == "Executed" and current.result_review == "Qualified"
            or accepted_plan or retained or closing_result
        )
        if not actionable:
            logger.info('Waiting for human review: title=%r.', current.title)
            continue
        excluded = {"proposal", "result", "curation", "revision"}
        if accepted_plan:
            # Preserve the operation identity when a terminal write succeeds but
            # its acknowledgement is lost before the checkpoint is saved.
            excluded.add("status")
        if current.proposal and current.proposal.kind == "retention":
            excluded.add("status")
        signal = {"owner": record["workflow_id"], "item": current.model_dump(exclude=excluded)}
        if closing_result:
            signal["item"]["status"] = "Executed"
        operation = "review:v2:" + digest(json.dumps(signal, sort_keys=True))
        if closing_result:
            if await DBOS.get_workflow_status_async(operation) is None:
                logger.warning("No matching acceptance operation for terminal Workbench item: title=%r status=%s.",
                               current.title, current.status)
                continue
            logger.info("Completing the saved acceptance decision: title=%r status=%s.", current.title, current.status)
        urls.append(await invoke(operation, self.proposals.review_item, record["source_key"], state))
    logger.info('Workbench pass completed: advanced=%d.', len(urls))
    return urls


@DBOS.workflow(name="ProposalWorkflows.review_item.v2")
@trace_call("workflow", "review_item")
async def review_item(self: WorkbenchWorkflows, key: str, state: dict) -> str:
    """Execute one approved snapshot or retain one accepted result.

    Args:
        key: Source identity in the local business index.
        state: Saved source, proposal and any previous result.

    Returns:
        Human-facing Workbench URL.
    """
    source = SourceMaterial.model_validate(state["source"])
    saved = WorkbenchItem.model_validate(state["item"])
    item = self.read_review(saved)
    await queue_feedback(self, item, source)
    if item.needs_input:
        logger.info('Clarification proposal awaits feedback reconciliation: title=%r.', item.title)
        return item.url
    if (
        item.result is not None and item.result.action_id == "plan"
        and item.status in {"Executed", "Finished"} and item.result_review == "Qualified"
    ):
        try:
            updated = self.accept_plan(source, item)
        except VersionConflict as exc:
            return await self.open_resolution(key, source, PendingWork(origin=item, result=item.result), str(exc))
        item.status = "Finished"
        await self.save_checkpoint(key, source, item)
        logger.info("Proposing execution of the accepted plan: title=%r.", item.result.plan.title)
        return await invoke("intake:v2:" + updated.intake_snapshot, self.submit_proposal, key, updated)
    if not self.source_matches(source):
        return await self.open_resolution(key, source, PendingWork(origin=item, result=item.result),
                                          "The source of this reviewed task has changed.")
    if item.publication_key != saved.publication_key:
        return await self.open_resolution(key, source, PendingWork(origin=item, result=item.result),
                                          "The reviewed publication has changed.")

    retention = item.proposal.kind == "retention" and item.status == "Open" and item.human_review == "Approved"
    if retention and (item.selected_action_id != "retain_material"
                      or not item.proposal.selected_action or item.proposal.selected_action.id != "retain_material"
                      or item.proposal_version != item.proposal.version):
        return await self.open_resolution(key, source, PendingWork(origin=item),
                                          "The approved destination or proposal version changed.")
    if item.status == "Open" and item.human_review == "Approved" and not retention:
        task = TaskRequest(workbench_url=item.url, proposal=item.proposal,
                           instruction=item.human_instruction, source=source)
        result = None
        try:
            result = await self.execute(task, item)
            if result.questions:
                self.request_input(source, item, "\n".join(result.questions))
                item.result = result
                item = self.read_review(item)
            else:
                if (item.selected_action_id in {"investigate_question", "investigate_literature"}
                        or getattr(item.proposal, "deliverable_format", "direct") != "direct") and not result.artifacts and result.plan is None:
                    result = await self.write_result(task, result)
                if result.questions:
                    self.request_input(source, item, "\n".join(result.questions))
                else:
                    item = self.save_result(source, item, result)
        except VersionConflict as error:
            return await self.open_resolution(key, source, PendingWork(origin=item, result=result), str(error))
        except Exception as error:
            try:
                self.save_error(item, f"{type(error).__name__}: {error}")
            except Exception:
                logger.exception("Could not report execution error: title=%r.", item.title)
            raise
    elif retention or (item.status == "Executed" and item.result_review == "Qualified"):
        try:
            decision = await self.extract(item, source)
        except VersionConflict as exc:
            return await self.open_resolution(key, source, PendingWork(origin=item, result=item.result), str(exc))
        for position, artifact in enumerate(decision.artifacts):
            identity = f"{item.page_id}:{item.proposal.version}:{item.publication_key}:{position}:{artifact.kind}"
            approved = not item.result_feedback.strip() and ((retention and not item.human_instruction.strip()) or bool(item.result and getattr(item.result, "manuscripts_written", False)))
            try:
                artifact = await self.write_manuscript(source, artifact, item, approved)
            except VersionConflict as exc:
                item.curation = decision
                return await self.open_resolution(key, source, PendingWork(origin=item, work=artifact, needs_destination=True), str(exc))
            decision.artifacts[position] = artifact
            try:
                receipt = self.publish_artifact(source, item, artifact, digest(identity))
            except TargetChanged as exc:
                if approved:
                    item.curation = decision
                    return await self.open_resolution(key, source, PendingWork(origin=item, work=artifact), str(exc))
                revised = artifact.model_copy(update={"target_revision": "", "target_version": None})
                try:
                    artifact = await self.write_manuscript(source, revised, item, False)
                    receipt = self.publish_artifact(source, item, artifact, digest(identity))
                except VersionConflict as exc:
                    item.curation = decision
                    return await self.open_resolution(key, source, PendingWork(origin=item, work=artifact), str(exc))
            except VersionConflict as exc:
                item.curation = decision
                return await self.open_resolution(key, source, PendingWork(origin=item, work=artifact), str(exc))
            await steward_saved(self, source, artifact, receipt.key, receipt.url, item,
                                earlier_publications=[entry.url for entry in decision.receipts])
            decision.receipts.append(receipt)
        item.curation = decision
        status = "Archived" if decision.artifacts else "Finished"
        try:
            self.close_item(source, item, status)
        except VersionConflict as exc:
            return await self.open_resolution(key, source, PendingWork(origin=item, result=item.result), str(exc))
        item.status = status

    await self.save_checkpoint(key, source, item)
    logger.info('Workbench work completed: title=%r status=%s.', item.title, item.status)
    return item.url


@DBOS.step(name="JobWorkflows.active")
@trace_call("step", "list_active")
def list_active(self: TaskWorkflows) -> list[dict]:
    """Read only managed items waiting for review.

    Returns:
        Local active pointers, excluding legacy Notion records.
    """
    records = self.index.list_active()
    logger.info("Loaded %d managed Open/Needs Input/Executed Workbench items from the local index.", len(records))
    return records


@DBOS.step(name="ProposalWorkflows.read_review")
@trace_call("step", "read_review")
def read_review(self: WorkbenchWorkflows, saved: WorkbenchItem) -> WorkbenchItem:
    """Combine live human fields with the runtime-owned structured payload.

    Args:
        saved: Last verified runtime snapshot.

    Returns:
        Current review state retaining local proposal and result data.
    """
    logger.info(
        'Reading current human review: title=%r.',
        saved.title,
        extra={"details": {'page': saved.page_id}},
    )
    current = self.services.workbench.read_item(saved.page_id)
    current.proposal = saved.proposal
    current.result = saved.result
    current.curation = saved.curation
    current.source_kind = saved.source_kind
    current.source_archive = getattr(saved, "source_archive", None)
    if saved.proposal and saved.proposal.kind == "retention" and current.human_review == "Approved" and current.status in {"Open", "Archived"}:
        current.retention_text = self.services.workbench.read_retention_text(current.page_id, saved.proposal.retention)
    logger.info(
        'Human review read: title=%r status=%s approval=%s acceptance=%s.',
        current.title,
        current.status,
        current.human_review,
        current.result_review,
        extra={"details": {'page': current.page_id}},
    )
    return current


@DBOS.step(name="ProposalWorkflows.execute")
@trace_call("step", "execute")
async def execute(self: WorkbenchWorkflows, task: TaskRequest, item: WorkbenchItem) -> TaskResult:
    """Checkpoint the actual deliverable before its Notion write.

    Args:
        task: Approved scope.
        item: Current approval and the capability displayed with its proposal.

    Returns:
        Completed deliverable with provider telemetry.
    """
    selected = task.proposal.selected_action
    if selected is None:
        raise RuntimeError("This proposal has no reviewed workflow; request revision and submit a fresh proposal")
    if item.selected_action_id != selected.id:
        raise VersionConflict("Selected Action differs from the capability approved with this proposal")
    if item.proposal_version != task.proposal.version:
        raise VersionConflict("Proposal Version differs from the reviewed proposal snapshot")
    source = task.source
    self.check_authorization(source, item)
    action = selected.id
    logger.info(
        'Executing approved task: title=%r task=%r action=%s source_version=%d.',
        task.proposal.title,
        task.proposal.action[:180],
        action,
        source.version,
        extra={"details": {'workbench': task.workbench_url}},
    )
    if action == "plan":
        result = await self.services.planner.execute(task)
        if result.plan is None and not result.questions:
            raise ValueError("Planner returned neither a concrete plan nor clarification questions")
    elif action == "answer_directly":
        result = await self.services.direct_answer.execute(task)
    elif action == "run_experiment":
        plan = task.proposal.execution_plan
        if plan is None or plan != source.effective_task.accepted_plan:
            raise ValueError("Experiment execution requires the human-qualified plan for this source version")
        result = await self.services.experiment.execute(task)
    elif action in {"investigate_question", "investigate_literature"}:
        logger.info("Dispatching approved action: title=%r capability=investigator action=%s.", task.proposal.title, action)
        scope = task.proposal.model_dump(include={"title", "purpose", "action", "plan", "expected_result", "execution_plan"})
        context = [json.dumps({"approved_proposal": scope, "human_instruction": task.instruction,
                               "original_source": source.context_data}, ensure_ascii=False)]
        if action == "investigate_question":
            history = await asyncio.to_thread(
                self.services.research_context.search,
                f"{source.title} {source.url} {task.proposal.title} {task.proposal.action[:500]}", limit=2,
            )
            if history:
                context.append(json.dumps({"private_research_context": [item.model_dump() for item in history]},
                                          ensure_ascii=False))
        request = InvestigationRequest(question=task.proposal.action, context=context,
                                       deliverable=task.proposal.expected_result)
        investigator = self.services.literature_investigator if action == "investigate_literature" else self.services.investigator
        report = await investigator.investigate(request)
        sections = [report.answer]
        if report.sources:
            sections.append("## Sources\n\n" + "\n".join(f"- [{e.title}]({e.url}) — {e.finding}" for e in report.sources))
        if report.limitations:
            sections.append("## Limitations\n\n" + "\n".join(f"- {limit}" for limit in report.limitations))
        result = TaskResult(content="\n\n".join(sections), process=report.process)
    elif action == "organize_material":
        commission = await self.services.curator.commission(source, item)
        works = [await author(self.services, source, assignment, item) for assignment in commission.artifacts]
        if works:
            content = works[0].content if len(works) == 1 else commission.reason
            result = TaskResult(content=content, artifacts=works, manuscripts_written=True)
        else:
            result = TaskResult(content=commission.reason, questions=[commission.reason])
    elif action == "propose_direction":
        result = await self.services.direction_proposer.execute(task)
    elif action == "complete_task":
        logger.info("Dispatching approved action: title=%r capability=task_worker action=%s.", task.proposal.title, action)
        result = await self.services.worker.execute(task)
    else:
        raise ValueError(f"Unsupported executable action: {action}")
    if action != "plan" and result.plan is not None:
        raise ValueError("Only the approved Planner capability can return an execution plan")
    result.action_id = action
    result.delivery_source = "executor"
    logger.info(
        'Task execution completed: title=%r action=%s result_characters=%d.',
        task.proposal.title,
        action,
        len(result.content),
        extra={"details": {'workbench': task.workbench_url}},
    )
    return result


@DBOS.step(name="ProposalWorkflows.write_result")
@trace_call("step", "write_result")
async def write_result(self, task: TaskRequest, result: TaskResult) -> TaskResult:
    from assistant.components.execution.writer.models import WritingRequest
    format = getattr(task.proposal, "deliverable_format", "direct")
    selected = getattr(task.proposal, "selected_action", None)
    # AMiner reports, supplied-material actions and older results without provenance stay offline.
    allow_web_search = (
        selected is not None and selected.id == "investigate_question"
        and getattr(result, "action_id", None) == selected.id
        and getattr(result, "delivery_source", None) == "executor"
    )
    request = WritingRequest(
        title=task.proposal.title, format="report" if format == "direct" else format,
        requirements=task.proposal.expected_result, human_instruction=task.instruction,
        allow_web_search=allow_web_search,
        materials={"proposal": task.proposal.context_data,
                   "source": task.source.context_data,
                   "research": result.context_data},
        full_text_verified=task.source.full_text_verified)
    manuscript = await self.services.writer.write(request)
    if not manuscript.ready_to_publish:
        return result.model_copy(update={"questions": [manuscript.missing_material or "Additional source material is needed"]})
    return result.model_copy(update={"content": manuscript.content, "manuscript": manuscript,
                                     "research_content": result.content})


@DBOS.step(name="ProposalWorkflows.save_error")
@trace_call("step", "save_error")
def save_error(self: WorkbenchWorkflows, item: WorkbenchItem, error: str) -> None:
    """Publish a short failure diagnosis without changing human approval.

    Args:
        item: Workbench entry whose execution or result publication failed.
        error: Original exception type and message.
    """
    self.services.workbench.save_error(item, error)


@DBOS.step(name="ProposalWorkflows.save_result")
@trace_call("step", "save_result")
def save_result(self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem, result: TaskResult) -> WorkbenchItem:
    """Recheck authorization live and verify the human-facing result write.

    Args:
        source: Executed source scope.
        item: Human decision snapshot authorizing execution.
        result: Checkpointed deliverable.

    Returns:
        Current page with the new result and pending acceptance.
    """
    current = self.services.workbench.read_item(item.page_id)
    expected_key = result_publication_key(item.proposal.version, result.model_dump_json(exclude={"process", "action_id"}))
    external = getattr(result, "delivery_source", None) == "external"
    if current.publication_key == expected_key and current.status == "Executed" and (external or current.result_review != "Unqualified"):
        # Recover a completed write without resetting a subsequent human review.
        if not external:
            self.services.workbench.save_result(item, result)
        current.proposal = item.proposal
        current.source_kind = item.source_kind
        current.source_archive = source.archive
        current.result = result
        logger.info(
            'Recovered verified execution result: title=%r status=%s; no model rerun required.',
            item.title,
            current.status,
            extra={"details": {'page': item.page_id}},
        )
        return current
    if external:
        self.check_authorization(source, item, submitted_report=result.content)
    else:
        self.check_authorization(source, item)
    self.services.workbench.save_result(item, result)
    current = self.services.workbench.read_item(item.page_id)
    if current.status != "Executed":
        raise RuntimeError(f"Execution result did not reach Executed: {current.status}")
    current.proposal = item.proposal
    current.source_kind = item.source_kind
    current.source_archive = source.archive
    current.result = result
    logger.info(
        'Execution result publication verified: title=%r status=%s.',
        current.title,
        current.status,
        extra={"details": {'page': current.page_id}},
    )
    return current


@DBOS.step(name="ProposalWorkflows.request_input")
@trace_call("step", "request_input")
def request_input(self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem, question: str) -> None:
    """Publish a clarification only while its authorization remains current.

    Args:
        source: Original input scope.
        item: Approved proposal awaiting necessary personal information.
        question: Focused user-owned choice or missing material.
    """
    logger.info(
        'Publishing clarification request: title=%r question_characters=%d.',
        item.title,
        len(question),
        extra={"details": {'page': item.page_id}},
    )
    current = self.services.workbench.read_item(item.page_id)
    expected_key = "clarification:" + digest(question)
    if current.publication_key == expected_key and current.publication_applied:
        self.services.workbench.request_input(item, question)
    else:
        self.check_authorization(source, item)
        self.services.workbench.request_input(item, question)
    item.proposal = item.proposal.model_copy(update={
        "kind": "clarification", "questions": [question], "review_title": f"请补充信息 · {item.proposal.title}",
        "review_text": question, "review_scope": "",
    })


@DBOS.step(name="ProposalWorkflows.extract")
@trace_call("step", "extract")
async def extract(self: WorkbenchWorkflows, item: WorkbenchItem, source: SourceMaterial | None = None) -> CurationDecision:
    """Checkpoint grounded extraction before archive writes.

    Args:
        item: Human-accepted result.

    Returns:
        Current extraction decision.
    """
    if source is not None:
        self.check_authorization(source, item)
    logger.info(
        'Curating %s: title=%r.',
        "approved material" if item.proposal.kind == "retention" else "accepted result",
        item.title,
        extra={"details": {'page': item.page_id}},
    )
    decision = await self.services.curator.extract(item, source)
    if item.proposal.kind == "retention":
        approved = item.proposal.retention
        if len(decision.artifacts) != 1 or any(
            artifact.kind != approved.kind or artifact.target_idea_page_id != approved.target_idea_page_id
            or artifact.target_page_id != approved.target_page_id
            for artifact in decision.artifacts
        ):
            raise ValueError("Curator changed the approved retention destination")
    elif not item.result.artifacts:
        for position, artifact in enumerate(decision.artifacts):
            if artifact.kind == "idea":
                logger.info("Retaining inferred research lead as a Spark pending adoption: title=%r.", artifact.title)
                decision.artifacts[position] = artifact.model_copy(update={"kind": "spark", "target_idea_page_id": None})
    # Explicitly retained papers may still need catalog metadata.
    papers = [artifact for artifact in decision.artifacts if artifact.kind == "paper"
              and (artifact.reading is None or artifact.reading.directions is None)]
    if papers:
        candidates = [PaperCandidate(id=str(i), title=paper.title, url=item.source_url,
                                     summary=paper.content) for i, paper in enumerate(papers)]
        display = await self.services.recommender.translate_pool(candidates, self.services.recommendation_tags.catalog())
        by_id = {entry.id: entry for entry in display.items}
        if len(display.items) != len(papers) or set(by_id) != {candidate.id for candidate in candidates}:
            raise ValueError("Paper classification returned different item identities")
        for i, paper in enumerate(papers):
            reading = paper.reading or PaperReadingMetadata()
            paper.reading = reading.model_copy(update={"directions": by_id[str(i)].directions,
                                                       "keywords": reading.keywords or by_id[str(i)].topics})
    logger.info(
        'Curation completed: title=%r retained_artifacts=%d.',
        item.title,
        len(decision.artifacts),
        extra={"details": {'page': item.page_id}},
    )
    return decision


@DBOS.step(name="ProposalWorkflows.publish_artifact")
@trace_call("step", "publish_artifact")
def publish_artifact(self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem, artifact: RetainedArtifact, key: str) -> PublicationReceipt:
    """Verify acceptance immediately before one retry-safe archive write.

    Args:
        source: Original input scope.
        item: Accepted result.
        artifact: Reusable material grounded in that result.
        key: Stable publication identifier.

    Returns:
        Verified archive receipt.
    """
    self.check_authorization(source, item)
    logger.info(
        'Publishing retained artifact: destination=%s title=%r.',
        artifact.kind,
        artifact.title[:120],
        extra={"details": {'workbench_page': item.page_id}},
    )
    receipt = self.services.publisher.publish(source, item.publication_context, artifact, key)
    logger.info(
        'Retained artifact verified.',
        extra={"details": {'workbench_page': item.page_id, 'url': receipt.url}},
    )
    return receipt


@DBOS.step(name="ProposalWorkflows.close_item")
@trace_call("step", "close_item")
def close_item(self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem, status: str) -> None:
    """Verify current review before applying a terminal visible status.

    Args:
        source: Original source version.
        item: Last human decision snapshot.
        status: Deprecated, Finished, or Archived.
    """
    current = self.services.workbench.read_item(item.page_id)
    if current.status == status:
        logger.info(
            'Terminal status already applied: title=%r status=%s.',
            item.title,
            status,
            extra={"details": {'page': item.page_id}},
        )
        return
    self.check_authorization(source, item)
    self.services.workbench.set_status(item, status)
    logger.info(
        'Workbench finalized: title=%r status=%s.',
        item.title,
        status,
        extra={"details": {'page': item.page_id}},
    )


def check_authorization(self: WorkbenchWorkflows, source: SourceMaterial, item: WorkbenchItem,
                        *, submitted_report: str | None = None) -> None:
    """Read authorization inside each write step, including retries.

    Args:
        source: Scope that must remain unchanged.
        item: Approval or acceptance snapshot used by the operation.
    """
    current = self.services.workbench.read_item(item.page_id)
    same_document = bool(item.document_fingerprint) and current.document_fingerprint == item.document_fingerprint
    if current.page_version_ref != item.page_version_ref and not same_document:
        raise VersionConflict("The reviewed Workbench document changed before publication.")
    fields = ("title", "source_url", "status", "human_review", "publication_key", "selected_action_id", "proposal_version")
    if submitted_report is None:
        fields += ("human_instruction", "result_review", "result_feedback")
    if not source_is_current(self, source) or any(getattr(current, field) != getattr(item, field) for field in fields):
        raise VersionConflict("Source, publication, or human authorization changed; publication stopped")
