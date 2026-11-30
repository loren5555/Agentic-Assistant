"""Current work shared by first intake and feedback-driven source revisions.

Source processors persist this task beside original material. Reconciler prepares
its replacement from human feedback; reasoning components receive its business
content while workflows keep versions, approvals and execution history.
"""

from pydantic import BaseModel, Field
from assistant.components.execution.planner.models import ExecutionPlan


class ReusableMaterial(BaseModel):
    """Describe an existing result or document useful for the current work."""

    title: str
    content: str
    url: str = ""


class CurrentTask(BaseModel):
    """Supply effective intent, explicit human requirements and reusable work."""

    objective: str
    human_requirements: list[str] = Field(default_factory=list)
    materials: list[ReusableMaterial] = Field(default_factory=list)
    accepted_plan: ExecutionPlan | None = None
