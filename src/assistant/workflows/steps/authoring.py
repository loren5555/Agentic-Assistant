"""Turn a source or an accepted Workbench result into a reader-facing publication.

Curator commissions each work. Writer receives its scope, original evidence, human
instructions and existing destination. Publisher returns a verified archive link.
"""

from __future__ import annotations

from assistant.components.data.version import PageVersion
from assistant.components.coordination.resolver import VersionConflict, source_is_current
import asyncio
from urllib.parse import urlsplit
from dbos import DBOS

from assistant.components.coordination.curator.models import RetainedArtifact
from assistant.components.data.sources.models import SourceArchive, SourceMaterial
from assistant.components.data.workbench.models import WorkbenchItem
from assistant.components.execution.briefer.models import PaperReadingMetadata
from assistant.components.recommendations.discovery.models import PaperCandidate
from logger import trace_call
from assistant.components.execution.writer.models import Manuscript, WritingRequest


@DBOS.step(name="ProposalWorkflows.commission_source")
@trace_call("step", "commission_source")
async def commission_source(self, source: SourceMaterial):
    if not source_is_current(self, source):
        raise VersionConflict(f"Source changed before commissioning: {source.title}")
    return await self.services.curator.commission(source)


async def author(services, source: SourceMaterial, assignment: RetainedArtifact,
                 item: WorkbenchItem | None = None, *, approved: bool = False) -> RetainedArtifact:
    """Read the destination and source evidence before writing or reusing the reviewed body."""
    target = None
    ref = assignment.target_page_id
    if not ref and assignment.kind in {"paper", "knowledge"}:
        ref = await asyncio.to_thread(services.publisher.locate, source, item.publication_context if item else None, assignment)
    if ref:
        target = await asyncio.to_thread(services.workspace.read_for_writing, ref,
                                         assignment.kind)
        assignment = assignment.model_copy(update={
            "target_page_id": target["ref"],
            "target_version": (getattr(assignment, "target_version", None) or
                               (PageVersion.model_validate(target["version"]) if target.get("version") else None)),
            "target_revision": assignment.target_revision or target["updated"],
        })
    if assignment.target_idea_page_id and not approved:
        target = await asyncio.to_thread(services.workspace.read_for_writing, assignment.target_idea_page_id, "idea")
    if assignment.kind == "paper" and not approved:
        catalog = await asyncio.to_thread(services.recommendation_tags.catalog)
        metadata = {**source.metadata, "Direction catalog": catalog}
        link = getattr(assignment.reading, "paper_url", "") or metadata.get("URL") or metadata.get("Link")
        if (assignment.contribution == "work" and not source.full_text_verified
                and isinstance(link, str) and link.startswith(("https://", "http://"))
                and link in source.context_content and (not item or item.selected_action_id == "organize_material")
                and urlsplit(link).hostname not in {"notion.so", "www.notion.so", "app.notion.com"}):
            evidence = await services.evidence.read(PaperCandidate(id=source.page_id, title=assignment.title, url=link), for_writing=True)
            metadata["Primary reading"] = evidence.model_dump(exclude={"process"})
        source = source.model_copy(update={"metadata": metadata})
    if approved:
        manuscript = Manuscript(content=assignment.content, summary=assignment.summary or assignment.reason,
                                illustrations=getattr(assignment, "illustrations", []),
                                reading=assignment.reading, evidence_level=assignment.evidence_level or "notes")
    else:
        if target:
            target = {key: value for key, value in target.items() if key not in {"version", "updated"}}
        materials = {"source": source.context_data, "assignment": assignment.context_data, "target": target}
        if item:
            materials.update(proposal=item.proposal.context_data,
                             result=item.result.context_data if item.result else None,
                             result_feedback=item.result_feedback)
        # Acceptance authorizes archiving the reviewed result, not a fresh investigation.
        allow_web_search = item is None or (
            item.status == "Open" and item.human_review == "Approved"
            and item.selected_action_id == "organize_material"
        )
        request = WritingRequest(title=assignment.title, format=assignment.kind,
                                 requirements=assignment.reason + "\n" + assignment.content,
                                 human_instruction=item.human_instruction if item else source.supplement,
                                 allow_web_search=allow_web_search,
                                 materials=materials, full_text_verified=source.full_text_verified)
        manuscript = await services.writer.write(request)
        if not manuscript.ready_to_publish:
            raise ValueError(manuscript.missing_material or "Manuscript needs additional evidence")
    reading = manuscript.reading or assignment.reading
    if assignment.kind == "paper":
        reading = reading or PaperReadingMetadata()
        reading = reading.model_copy(update={"summary": reading.summary or manuscript.summary,
            "paper_url": reading.paper_url or getattr(assignment.reading, "paper_url", ""),
            "directions": reading.directions if reading.directions is not None else getattr(assignment.reading, "directions", None)})
    return assignment.model_copy(update={"content": manuscript.content, "reading": reading,
        "illustrations": getattr(manuscript, "illustrations", []),
        "evidence_level": manuscript.evidence_level, "summary": manuscript.summary})


@DBOS.step(name="ProposalWorkflows.write_manuscript")
@trace_call("step", "write_manuscript")
async def write_manuscript(self, source: SourceMaterial, assignment: RetainedArtifact,
                           item: WorkbenchItem | None = None, approved: bool = False):
    if item:
        self.check_authorization(source, item)
    elif not source_is_current(self, source):
        raise VersionConflict(f"Source changed before writing: {source.title}")
    return await author(self.services, source, assignment, item, approved=approved)


@DBOS.step(name="ProposalWorkflows.publish_manuscript")
@trace_call("step", "publish_manuscript")
def publish_manuscript(self, source: SourceMaterial, work: RetainedArtifact, key: str) -> SourceArchive:
    if not source_is_current(self, source):
        raise VersionConflict(f"Source changed before publication: {source.title}")
    receipt = self.services.publisher.publish(source, None, work, key)
    return SourceArchive(url=receipt.url, destination="papers" if work.kind == "paper" else "knowledge",
                         evidence_level=work.evidence_level, summary=work.summary)
