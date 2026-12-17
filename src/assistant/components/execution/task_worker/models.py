"""Approved work and the deliverable returned by an executor."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from assistant.components.coordination.proposer.models import Proposal
from assistant.runtime.records import ExecutionProcess
from assistant.components.data.sources.models import SourceMaterial
from assistant.components.coordination.curator.models import RetainedArtifact
from assistant.components.execution.planner.models import ExecutionPlan


class TaskRequest(BaseModel):
    """Hand off one approved source snapshot to an executor.

    Attributes:
        workbench_url: Proposal and review record.
        proposal: Approved scope, including its version.
        instruction: Human instructions supplementing this task.
        source: Effective source snapshot, including feedback and history.
    """

    workbench_url: str
    proposal: Proposal
    instruction: str
    source: SourceMaterial

    @property
    def context_data(self) -> dict:
        """Present one approved work assignment and its relevant references."""
        return {"task": self.proposal.context_data, "human_instruction": self.instruction,
                "materials": self.source.context_data}


from assistant.components.execution.writer.models import Manuscript


class TaskResult(BaseModel):
    """Present the deliverable produced for an approved proposal.

    Attributes:
        content: Completed answer or report in Markdown.
        action_id: Capability selected by the execution router.
        delivery_source: Origin of the reviewed deliverable, recorded at intake.
        process: Runtime telemetry, not model-generated content.
        artifacts: Structured outputs proposed for retention after acceptance.
        plan: Concrete plan produced by the Planner for separate review.
        questions: Essential user-owned information needed to complete the task.
    """

    model_config = ConfigDict(extra="forbid")

    content: str
    manuscripts_written: SkipJsonSchema[bool] = False
    manuscript: SkipJsonSchema[Manuscript | None] = None
    research_content: SkipJsonSchema[str] = ""
    artifacts: list[RetainedArtifact] = Field(default_factory=list)
    plan: ExecutionPlan | None = None
    questions: list[str] = Field(default_factory=list)
    delivery_source: SkipJsonSchema[Literal["executor", "external"]] = Field(
        default="executor", exclude_if=lambda value: value == "executor",
    )
    action_id: SkipJsonSchema[str] = ""
    process: SkipJsonSchema[ExecutionProcess | None] = None

    def history_json(self) -> str:
        """Keep source history readable without copying HTML attachments or telemetry."""
        return self.model_dump_json(exclude={
            "process": True,
            "manuscript": {"illustrations"},
            "artifacts": {"__all__": {"illustrations"}},
        })

    @property
    def context_data(self) -> dict:
        """Supply completed work without execution bookkeeping."""
        material = self.model_dump(include={"content", "research_content", "plan", "questions"})
        material["artifacts"] = [artifact.context_data for artifact in self.artifacts]
        return material
