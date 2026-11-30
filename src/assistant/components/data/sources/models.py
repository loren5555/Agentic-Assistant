"""Material submitted for interpretation and proposal drafting."""

from assistant.components.data.version import PageVersion
from typing import Literal
import hashlib
import json
from pydantic import BaseModel, Field
from assistant.components.execution.planner.models import ExecutionPlan
from assistant.components.data.sources.task import CurrentTask, ReusableMaterial


SourceKind = Literal["inbox", "todo", "notero", "simpread", "paper", "interest", "feed", "pool", "brainstorm"]


class SourceHistory(BaseModel):
    """Checkpoint one feedback round and its prepared replacement task.

    Attributes:
        key: Stable identity preventing duplicate feedback application.
        workbench_url: Previous proposal and result for human inspection.
        feedback: Human-requested change.
        result: Previous deliverable, when available.
        proposal: Previous proposal, including clarification questions and rationale.
        accepted_plan: Human-qualified plan available to the next proposal.
    """

    key: str
    workbench_url: str
    feedback: str
    result: str = ""
    proposal: str = ""
    accepted_plan: ExecutionPlan | None = None
    current_task: CurrentTask | None = None


class SourceArchive(BaseModel):
    """Verified reading product supplied alongside the original material."""

    url: str
    destination: Literal["papers", "knowledge"]
    summary: str
    evidence_level: str


class SourceMaterial(BaseModel):
    """Describe material submitted by a human.

    Attributes:
        kind: Input database containing this material.
        page_id: Source page identifier.
        url: Source link retained after intake closes.
        title: Original input title.
        text: Meaningful source properties and page content.
        revision: Source edit timestamp at intake.
        version: Semantic input version, advanced by reconciliation.
        supplement: Current human requirements, editable on the source.
        history: Historical snapshots read for recovery, excluded from model context.
        metadata: Source-specific reading and provenance fields.
        full_text_verified: Whether the actual original text was retrieved.
        organization: Derived interpretation, never part of source identity.
    """

    kind: SourceKind
    page_id: str
    url: str
    title: str
    text: str
    revision: str
    version: int = 1
    supplement: str = ""
    history: list[SourceHistory] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
    full_text_verified: bool = False
    organization: str = ""
    archive: SourceArchive | None = None
    additional_archives: list[SourceArchive] = Field(default_factory=list, exclude_if=lambda v: not v)
    current_task: CurrentTask | None = None
    feedback_key: str = ""

    @property
    def effective_task(self) -> CurrentTask:
        """Read current intent, including material from an older source snapshot."""
        if self.current_task is not None:
            if self.supplement != "\n\n".join(self.current_task.human_requirements):
                return self.current_task.model_copy(update={
                    "human_requirements": [self.supplement] if self.supplement else []})
            return self.current_task
        materials = []
        plan = None
        if self.history:
            latest = self.history[-1]
            plan = latest.accepted_plan
            if latest.result:
                try:
                    result = json.loads(latest.result)
                except json.JSONDecodeError:
                    result = {"content": latest.result}
                content = result.get("research_content") or result.get("content", "")
                if content:
                    materials.append(ReusableMaterial(title="Available previous work", content=content,
                                                      url=latest.workbench_url))
        return CurrentTask(objective=self.title, human_requirements=[self.supplement] if self.supplement else [],
                           materials=materials, accepted_plan=plan)

    @property
    def context_data(self) -> dict:
        """Project meaningful material without workflow state or historical records."""
        return {"kind": self.kind, "title": self.title, "url": self.url,
                "text": self.text, "metadata": self.metadata,
                "task": self.effective_task.model_dump(exclude_none=True),
                "full_text_verified": self.full_text_verified,
                "organization": self.organization,
                "archive": self.archive.model_dump() if self.archive else None,
                "additional_archives": [entry.model_dump() for entry in self.additional_archives]}

    @property
    def page_version_ref(self) -> PageVersion:
        return PageVersion(page_id=self.page_id, page_name=self.title, last_modified_time=self.revision, page_version=self.version)

    @property
    def intake_snapshot(self) -> str:
        """Identify a proposal input by its origin, semantic version and edit time."""
        identity = [self.kind, self.page_id, self.version, self.revision]
        return "snapshot:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    @property
    def fingerprint(self) -> str:
        """Identify the stored source version without inspecting its body."""
        return self.page_version_ref.identifier

    @property
    def context_content(self) -> str:
        """Provide complete effective material to stateless reasoning components.

        Returns:
            Original text, current feedback and relevant previous work.
        """
        return json.dumps(self.context_data, ensure_ascii=False)
