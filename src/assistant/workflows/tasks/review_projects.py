"""Revisit active research with the same serialized Steward that handles new events."""

from __future__ import annotations

from typing import TYPE_CHECKING

from dbos import DBOS, SetWorkflowAttributes

from assistant.components.coordination.project_steward.models import ProjectEvent
from assistant.runtime.records import digest
from assistant.runtime.recovery import invoke
from assistant.workflows.steps.project_steward import PROJECT_STEWARD_QUEUE, event_workflow_id, store_for
from logger import trace_call

if TYPE_CHECKING:
    from assistant.runtime.application import TaskWorkflows


def _cursor(destination: str, kind: str) -> str:
    """Keep rotation separate from reviewed inputs and Workbench polling."""
    return f"project-review:{destination}:{kind}"


@DBOS.step(name="JobWorkflows.select_project_reviews")
@trace_call("step", "select_project_reviews")
def select_project_reviews(self: TaskWorkflows, destination: str, page_id: str | None) -> dict:
    """Select two Ideas and a Project, or the manually named research thread."""
    cursors = {kind: (self.index.get(_cursor(destination, kind)) or {}).get("page_id")
               for kind in ("idea", "project")}
    return store_for(self.proposals, destination).reviews.seeds(page_id, cursors)


@DBOS.step(name="JobWorkflows.read_review_evidence")
@trace_call("step", "read_review_evidence")
def read_review_evidence(self: TaskWorkflows, destination: str, kind: str, page_id: str) -> ProjectEvent | None:
    """Read current research evidence and its provenance once per job."""
    return store_for(self.proposals, destination).reviews.event(kind, page_id)


@DBOS.step(name="JobWorkflows.finish_project_review")
def finish_project_review(
    self: TaskWorkflows, destination: str, kind: str, event: ProjectEvent, review_id: str,
) -> None:
    """Advance the rotation after the serialized review has finished."""
    self.index.save(_cursor(destination, kind), event.event_id, review_id, event.page_id, "Reviewed")


def summary(event: ProjectEvent) -> dict:
    """Make the inspected evidence and coverage limits visible without copying private notes."""
    return {
        "title": event.title, "url": event.source_url, "kind": event.review_seed.collection,
        "sources": [note.model_dump(exclude={"text"}) for note in event.evidence],
        "truncated": event.evidence_truncated or event.review_seed.truncated or any(n.truncated for n in event.evidence),
    }


@DBOS.workflow(name="JobWorkflows.review_projects")
@trace_call("workflow", "review_projects")
async def review_projects(self: TaskWorkflows, page_id: str | None = None) -> dict:
    """Use durable evidence identities and serialize writes with ordinary Steward events."""
    destination = self.proposals.project_steward_route()
    if not destination:
        raise ValueError("Configure Projects and Tasks and run setup --project-steward before review-projects")
    selection = self.select_project_reviews(destination, page_id)
    results = []
    covered = {}
    for kind, ref in selection["seeds"]:
        event = self.read_review_evidence(destination, kind, ref)
        if not event:
            results.append({"page_id": ref, "status": "source_changed"})
            continue
        evidence = {(note.page_id, note.revision) for note in event.evidence}
        if ref in covered and evidence <= covered[ref]:
            results.append({**summary(event), "status": "reviewed_with_idea"})
        else:
            workflow_id = event_workflow_id(destination, event.event_id)
            prior = await DBOS.get_workflow_status_async(workflow_id)
            # An edit between retrieval and planning did not produce a decision.
            # Retry that revision separately without making every append a new event.
            if prior and prior.status == "SUCCESS" and prior.output.get("status") == "source_changed":
                workflow_id += ":" + digest(event.review_seed.revision)
                prior = await DBOS.get_workflow_status_async(workflow_id)
            reused = prior is not None and prior.status == "SUCCESS"
            with SetWorkflowAttributes({"title": f"回顾研究项目 · {event.title[:160]}"}):
                outcome = await invoke(workflow_id, self.proposals.steward_project_event,
                                       destination, event, None, queue_name=PROJECT_STEWARD_QUEUE)
            for project_id in outcome.get("project_ids", []):
                covered.setdefault(project_id, set()).update(evidence)
            results.append({**summary(event), **outcome, "workflow_id": workflow_id, "reused": reused})
        if not page_id and results[-1]["status"] != "source_changed":
            self.finish_project_review(destination, kind, event, DBOS.workflow_id)
    return {"reviews": results, "catalog_truncated": selection["catalog_truncated"]}


def preview_projects(services, page_id: str | None) -> dict:
    """Inspect evidence locally without a model, job, cursor update or Notion write."""
    from plugins._shared.notion.excerpts import prompt_data
    store = services.project_steward_store
    selection = store.reviews.seeds(page_id, {})
    previews = []
    for kind, ref in selection["seeds"]:
        event = store.reviews.event(kind, ref)
        if not event:
            previews.append({"page_id": ref, "status": "source_changed"})
            continue
        context = store.read_context(event)
        previews.append({
            **summary(event), "research_notes": event.review_seed.text[:1400],
            "projects": [
                {**p.model_dump(include={"project_id", "title", "url", "goal", "explicitly_associated"}),
                 "latest_notes": prompt_data(p.text[-1200:])}
                for p in context.projects
            ],
            "projects_truncated": context.projects_truncated,
        })
    return {"preview": True, "reviews": previews, "catalog_truncated": selection["catalog_truncated"]}
