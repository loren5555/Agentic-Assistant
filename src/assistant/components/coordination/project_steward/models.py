"""Project evidence and the scoped decisions that it can support."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.json_schema import SkipJsonSchema

from assistant.runtime.records import ExecutionProcess

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ProjectStatus = Literal["Active", "Planning", "Paused", "Completed"]
ProjectType = Literal["Research", "Engineering", "External", "Personal", "Other"]
TaskStatus = Literal["Inbox", "Planned", "Doing", "Blocked", "Done"]
TaskPriority = Literal["High", "Medium", "Low"]


class ProjectContextChanged(RuntimeError):
    """A project changed during preflight, before the plan made durable writes."""


class ProjectEvent(BaseModel):
    """One durable artifact and the lineage already established by the workflow."""

    event_id: Text
    phase: Literal["organized", "saved"]
    page_id: Text
    title: Text
    text: str = ""
    source_url: str | None = None
    output_url: str | None = None
    originating_project_ids: list[str] = Field(default_factory=list)
    goal: str | None = None
    source_links: list[str] = Field(default_factory=list)
    text_truncated: bool = False
    stated_deadlines: list[date] = Field(default_factory=list)


class ProjectTaskSnapshot(BaseModel):
    """An existing human task available when judging whether work is already covered."""

    task_id: Text
    title: str
    description: str = ""
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    due_date: date | None = None


class ProjectSnapshot(BaseModel):
    """The project record, its history and the associated human tasks."""

    project_id: Text
    title: str
    url: str | None = None
    goal: str = ""
    status: ProjectStatus | None = None
    type: ProjectType | None = None
    text: str = ""
    tasks: list[ProjectTaskSnapshot] = Field(default_factory=list)
    revision: str = ""
    explicitly_associated: bool = False
    text_truncated: bool = False
    tasks_truncated: bool = False


class ProjectContext(BaseModel):
    """The single triggering event and the current context visible to the steward."""

    event: ProjectEvent
    projects: list[ProjectSnapshot]
    projects_truncated: bool = False


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: Text = Field(description="Exact ID from an existing project in the supplied context.")
    relevance: Text = Field(description="How this artifact serves this project's own goal.")
    progress: Text | None = Field(
        default=None, description="Observed progress or change in judgment supported by the artifact.",
    )


class NewProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Text
    goal: Text
    type: ProjectType
    status: ProjectStatus
    relevance: Text = Field(description="How this artifact supports the new project's continuing goal.")
    progress: Text | None = Field(default=None, description="Established progress toward that goal.")


class ProjectTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Text
    description: Text
    priority: TaskPriority
    project_id: Text | None = Field(description="Exact existing project ID, or null for the new project.")
    due_date: date | None = Field(default=None, description="Exact date explicitly stated for this task.")


class ProjectPlan(BaseModel):
    """Ordinary changes and any choice that belongs to the researcher."""

    model_config = ConfigDict(extra="forbid")

    updates: list[ProjectUpdate] = Field(default_factory=list)
    new_project: NewProject | None = None
    task: ProjectTask | None = None
    decision_note: Text | None = None
    process: SkipJsonSchema[ExecutionProcess | None] = None

    def validate_against(self, context: ProjectContext) -> None:
        """Check project targets and retain only an explicitly stated deadline."""
        project_ids = {project.project_id for project in context.projects}
        update_ids = {update.project_id for update in self.updates}
        if len(update_ids) != len(self.updates):
            raise ValueError("Project plan contains repeated updates for one project")
        if not update_ids <= project_ids:
            raise ValueError("Project plan updates a project outside the supplied context")
        if self.task is None:
            return
        if self.task.project_id is None:
            if self.new_project is None:
                raise ValueError("A task for a new project requires that project in the plan")
        elif self.task.project_id not in project_ids:
            raise ValueError("Project plan assigns a task outside the supplied context")
        elif self.task.project_id not in update_ids:
            raise ValueError("A task's existing project must include an association update")
        if self.task.due_date is not None and self.task.due_date not in context.event.stated_deadlines:
            self.task = self.task.model_copy(update={"due_date": None})
