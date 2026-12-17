"""Organize each source version and complete its selected intake steps.

Input origin:
    Source processors supply original material and the latest human feedback.
Output destination:
    Curator, Writer and Publisher archive reusable material in Papers or Knowledge.
    Proposer receives the original plus any archive for outstanding Workbench tasks.
Responsibility:
    Checkpoint archive publication before drafting. Acknowledge the source last.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
import json

from dbos import DBOS

from assistant.components.data.sources.models import SourceArchive, SourceMaterial
from assistant.components.coordination.organizer.models import OrganizedInformation
from assistant.components.execution.briefer.models import ReadingBrief, ReadingMaterial
from assistant.components.coordination.proposer.models import Proposal
from assistant.components.data.workbench.models import WorkbenchItem
from assistant.runtime.records import digest
from assistant.runtime.agent_context import use_instructions
from assistant.components.coordination.resolver import DestinationUnavailable, TargetChanged, VersionConflict, source_is_current
from assistant.workflows.steps.resolution import PendingWork, draft_current
from assistant.workflows.steps.project_steward import steward_organized, steward_saved
from logger import get_logger, trace_call

if TYPE_CHECKING:
    from assistant.runtime.application import WorkbenchWorkflows

logger = get_logger("assistant.workflows.steps.submit_proposal")


@DBOS.workflow(name="ProposalWorkflows.intake_item")
@trace_call("workflow", "submit_proposal")
async def submit_proposal(self: WorkbenchWorkflows, key: str, source: SourceMaterial) -> str | None:
    """Complete the selected archive and proposal work for one source.

    Args:
        key: Stable raw input key.
        source: Captured material for this intake version.

    Returns:
        Workbench URL, archive URL for archive-only material, or None for a skipped item.
    """
    logger.info(
        'Organizing input: title=%r.', source.title,
        extra={"details": {'source_page': source.page_id, 'workflow': DBOS.workflow_id}},
    )
    context = self.recall_memory("organizer")
    source = await self.organize_source(source, context["instructions"])
    decision = OrganizedInformation.model_validate_json(source.organization)
    await steward_organized(self, source)
    propose = decision.worth_proposing or source.effective_task.accepted_plan is not None
    if decision.worth_archiving:
        try:
            commission = await self.commission_source(source)
        except VersionConflict:
            latest = self.read_source(source)
            return await draft_current(self, key, latest)
        return await complete_archives(self, key, source, PendingWork(remaining=commission.artifacts, propose=propose))
    return await finish_intake(self, key, source, propose)


async def complete_archives(self, key, source, pending, *, refresh=False):
    """Resume at the first unpublished work and keep earlier archive receipts."""
    archives = list(pending.archives)
    assignments = ([pending.work] if pending.work else []) + pending.remaining
    propose = pending.propose
    for offset, assignment in enumerate(assignments):
        position = pending.position + offset
        if refresh and offset == 0:
            assignment = assignment.model_copy(update={"target_revision": "", "target_version": None})
        if pending.work and offset == 0 and not refresh:
            work = pending.work
        else:
            try:
                work = await self.write_manuscript(source, assignment)
            except DestinationUnavailable as exc:
                retained = PendingWork(work=assignment, remaining=assignments[offset+1:], archives=archives,
                                       position=position, propose=propose, needs_destination=True)
                return await self.open_resolution(key, source, retained, str(exc))
            except VersionConflict as exc:
                latest = self.read_source(source)
                retained = PendingWork(work=assignment, remaining=assignments[offset+1:], archives=archives,
                                       position=position, propose=propose)
                if refresh:
                    return await self.open_resolution(key, latest, retained, str(exc), previous=source)
                decision = await self.resolve_source_change(latest, assignment)
                if decision.action == "ask":
                    return await self.open_resolution(key, latest, retained, decision.reason, previous=source)
                if decision.action == "new_proposal":
                    latest.organization = decision.reason
                    if archives:
                        latest.archive, *latest.additional_archives = archives
                    return await draft_current(self, key, latest)
                return await complete_archives(self, key, latest, retained, refresh=True)
        if work.evidence_level == "metadata":
            propose = True
            continue
        publication = (pending.publication if offset == 0 else "") or digest(
            f"{source.kind}:{source.page_id}:{source.fingerprint}:{position}:{work.kind}")
        continuation = PendingWork(work=work, remaining=assignments[offset+1:], archives=archives,
                                   position=position, publication=publication, propose=propose)
        try:
            receipt = self.publish_manuscript(source, work, publication)
        except VersionConflict as exc:
            logger.info("Resolving a publication change for %s: %s", source.title, type(exc).__name__)
            latest = self.read_source(source)
            latest.organization = source.organization
            continuation.needs_destination = isinstance(exc, DestinationUnavailable)
            if refresh or continuation.needs_destination:
                return await self.open_resolution(key, latest, continuation, str(exc), previous=source)
            if not isinstance(exc, TargetChanged):
                decision = await self.resolve_source_change(latest, work)
                if decision.action == "ask":
                    return await self.open_resolution(key, latest, continuation, decision.reason, previous=source)
                if decision.action == "new_proposal":
                    latest.organization = decision.reason + "\nExisting manuscript:\n" + work.content
                    if archives:
                        latest.archive, *latest.additional_archives = archives
                    return await draft_current(self, key, latest)
            return await complete_archives(self, key, latest, continuation, refresh=True)
        await steward_saved(self, source, work, publication, receipt.url,
                            earlier_publications=[entry.url for entry in archives])
        archives.append(receipt)
    if archives:
        archives.sort(key=lambda entry: entry.destination != "papers")
        source = source.model_copy(update={"archive": archives[0], "additional_archives": archives[1:]})
    return await finish_intake(self, key, source, propose)


async def finish_intake(self, key, source, propose):
    if not propose:
        self.acknowledge(source)
        logger.info("Input finished: title=%r.", source.title)
        return source.archive.url if source.archive else None
    return await draft_current(self, key, source)


@DBOS.step(name="ProposalWorkflows.organize_source")
@trace_call("step", "organize_source")
async def organize_source(self: WorkbenchWorkflows, source: SourceMaterial, instructions: str | None = None) -> SourceMaterial:
    """Checkpoint shared interpretation before proposal drafting.

    Args:
        source: Complete effective input version.

    Returns:
        The same source with a derived interpretation for Proposer.
    """
    if not source_is_current(self, source):
        source = self.read_current_source(source)
    with use_instructions(instructions):
        interpretation = await self.services.organizer.organize(source)
    return source.model_copy(update={"organization": interpretation.model_dump_json()})


@DBOS.step(name="ProposalWorkflows.brief_source")
@trace_call("step", "brief_source")
async def brief_source(self: WorkbenchWorkflows, material: ReadingMaterial) -> ReadingBrief:
    """Replay the historical Briefer step; current archival uses Curator and Writer."""
    metadata = {**material.metadata, "Direction catalog": self.services.recommendation_tags.catalog()}
    return await self.services.briefs.brief(material.model_copy(update={"metadata": metadata}))


@DBOS.step(name="ProposalWorkflows.publish_source_brief")
@trace_call("step", "publish_source_brief")
def publish_source_brief(self: WorkbenchWorkflows, material: ReadingMaterial, brief: ReadingBrief) -> SourceArchive:
    """Verify publication and pass its link and evidence scope to Proposer."""
    receipt = self.services.publisher.publish_source_brief(material, brief)
    return SourceArchive(url=receipt.url, destination=brief.destination, evidence_level=brief.evidence_level,
                         summary=brief.reading.summary or brief.content)


@DBOS.step(name="ProposalWorkflows.draft")
@trace_call("step", "draft")
async def draft(self: WorkbenchWorkflows, source: SourceMaterial, instructions: str | None = None) -> Proposal:
    """Checkpoint one provider draft separately from external publication.

    Args:
        source: Grounded input material.

    Returns:
        Provider-generated proposal.
    """
    logger.info(
        'Drafting proposal: title=%r source=%s version=%d.',
        source.title,
        source.kind,
        source.version,
        extra={"details": {'page': source.page_id}},
    )
    if not source_is_current(self, source):
        raise VersionConflict(f"Source changed before proposal drafting: {source.title}")
    with use_instructions(instructions):
        proposal = await self.services.proposer.draft(source)
    proposal.execution_plan = source.effective_task.accepted_plan
    proposal.source_fingerprint = source.fingerprint
    proposal.version = source.version
    logger.info(
        'Proposal drafted: title=%r version=%d proposal_kind=%s plan_steps=%d questions=%d.',
        proposal.title,
        proposal.version,
        proposal.kind,
        len(proposal.plan),
        len(proposal.questions),
        extra={"details": {'source_page': source.page_id}},
    )
    return proposal


@DBOS.step(name="ProposalWorkflows.publish_proposal")
@trace_call("step", "publish_proposal")
def publish_proposal(self: WorkbenchWorkflows, source: SourceMaterial, proposal: Proposal) -> WorkbenchItem:
    """Publish and re-fetch one proposal with its confirmation property.

    Args:
        source: Original input.
        proposal: Checkpointed draft.

    Returns:
        Verified page retaining the runtime payload.
    """
    logger.info(
        'Publishing proposal: title=%r version=%d.',
        proposal.title,
        proposal.version,
        extra={"details": {'source_page': source.page_id}},
    )
    if not source_is_current(self, source):
        raise VersionConflict(f"Source changed before proposal publication: {source.title}")
    # Every changed input is a fresh proposal; previous work remains history.
    item = self.services.workbench.submit(source, proposal, DBOS.workflow_id)
    item.proposal = proposal
    item.source_kind = source.kind
    item.source_archive = source.archive
    logger.info(
        'Proposal publication verified: title=%r version=%d status=%s.',
        item.title,
        proposal.version,
        item.status,
        extra={"details": {'page': item.page_id}},
    )
    return item


@DBOS.step(name="ProposalWorkflows.checkpoint")
@trace_call("step", "save_checkpoint")
async def save_checkpoint(self: WorkbenchWorkflows, key: str, source: SourceMaterial, item: WorkbenchItem) -> None:
    """Save machine state in DBOS before advancing its local index pointer.

    Args:
        key: Stable raw input identity.
        source: Input scope represented by the proposal.
        item: Current report, deliverable, extraction, and human decisions.
    """
    state = {"source": source.model_dump(mode="json"), "item": item.model_dump(mode="json")}
    traces = {"proposal": item.proposal.process if item.proposal else None,
              "routing": item.proposal.routing_process if item.proposal else None,
              "result": item.result.process if item.result else None}
    report_directory = self.directory / "process"
    report_directory.mkdir(parents=True, exist_ok=True)
    traces = {name: value.model_dump(mode="json") for name, value in traces.items() if value is not None}
    if traces:
        path = report_directory / f"{digest(DBOS.workflow_id)}.json"
        path.write_text(json.dumps(traces, ensure_ascii=False, indent=2), encoding="utf-8")
    await DBOS.set_event_async("state", state)
    self.index.save(key, source.intake_snapshot, DBOS.workflow_id, item.page_id, item.status)
    logger.debug(
        'Business state checkpoint saved: status=%s.',
        item.status,
        extra={"details": {'page': item.page_id, 'workflow': DBOS.workflow_id}},
    )


@DBOS.step(name="ProposalWorkflows.acknowledge")
@trace_call("step", "acknowledge")
def acknowledge(self: WorkbenchWorkflows, source: SourceMaterial) -> None:
    """Close raw intake only after its destination is verified.

    Args:
        source: Original source to acknowledge.
    """
    revision = self.services.processor(source.kind).acknowledge(source)
    if revision:
        # The acknowledgement itself can advance Notion's last_edited_time.
        confirmed = source.model_copy(update={"revision": revision})
        self.index.record_acknowledgement(source.intake_snapshot, confirmed.intake_snapshot)
        self.index.record_acknowledgement(source.page_version_ref.identifier, confirmed.page_version_ref.identifier)


@DBOS.step(name="ProposalWorkflows.read_source")
@trace_call("step", "read_source")
def read_source(self: WorkbenchWorkflows, source: SourceMaterial) -> SourceMaterial:
    """Refresh the raw input while respecting independent source interfaces.

    Args:
        source: Source identity retained in DBOS.

    Returns:
        Current meaningful source material.
    """
    current = self.read_current_source(source)
    return current


def read_current_source(self: WorkbenchWorkflows, source: SourceMaterial) -> SourceMaterial:
    """Read live scope without reusing an earlier checkpoint during writes.

    Args:
        source: Raw input identity.

    Returns:
        Current material for an authorization comparison.
    """
    current = self.services.processor(source.kind).read(source)
    return current
