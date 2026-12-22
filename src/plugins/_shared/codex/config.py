"""Model and invocation settings shared by Codex capabilities."""

import os
from pathlib import Path
import shutil

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from plugins.execution.tools import RoleTools


class CodexSettings(BaseModel):
    """Configure independent routing, investigation and public research invocations.

    Attributes:
        router_model: Routing model identifier, or None for the CLI default.
        router_effort: Routing reasoning effort, or None for the CLI default.
        timeout_seconds: Maximum routing invocation duration.
        executable: Codex CLI executable name or path.
        investigator_model: Investigation model identifier.
        investigator_effort: Investigation reasoning effort.
        investigator_timeout_seconds: Maximum investigation invocation duration.
        brainstorm_model: Optional exploration model; defaults to the signed-in CLI model.
        brainstorm_effort: Reasoning effort for research synthesis.
        brainstorm_timeout_seconds: Exploration deadline including web search.
        project_steward_model: Model used to assess an event against current projects.
        project_steward_effort: Reasoning effort for project maintenance.
        project_steward_timeout_seconds: Deadline for deciding changes on one event.
        discovery_model: Candidate search model, falling back to investigator_model.
        discovery_effort: Search effort, falling back to investigator_effort.
        discovery_timeout_seconds: Legacy Discovery and historical topic-extraction replay deadline.
        collector_timeout_seconds: Deadline per Codex session including watch interpretation and tools.
        collector_light_effort: Reasoning effort for light acquisition and refills.
        collector_deep_effort: Reasoning effort for deep acquisition.
        discovery_max_candidates: Upper bound on discovered candidates per day.
        discovery_recent_days: Recent-paper window ending on the requested day.
        evidence_model: Reading model, falling back to investigator_model.
        evidence_effort: Reading effort, falling back to investigator_effort.
        evidence_timeout_seconds: Deadline for reading one candidate.
        writer_model: General manuscript model, with optional paper/feed overrides.
        writer_effort: Reasoning effort used when no writing-profile override is set.
        writer_web_search: Permit public verification within the writing commission.
        writer_timeout_seconds: Manuscript deadline before reserving time for illustration.
        illustrator_timeout_seconds: Maximum generation time per drawing.
        illustration_budget_seconds: Extra time shared by all drawing calls and review.
        planner_model: Model for a concrete, separately reviewed execution plan.
        planner_effort: Planning reasoning effort.
        planner_timeout_seconds: Deadline including public prerequisite research.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tools: RoleTools = RoleTools()
    router_model: str | None = None
    router_effort: str | None = None
    timeout_seconds: float = 120
    executable: str = Field(default="codex", validate_default=True)
    investigator_model: str | None = None
    investigator_effort: str | None = None
    investigator_timeout_seconds: float = 300

    illustrator_model: str = "gpt-6.3-astra"
    illustrator_effort: str = "high"
    illustrator_timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)
    illustration_budget_seconds: float = Field(default=3600, gt=0, allow_inf_nan=False)
    writer_model: str | None = None
    writer_effort: str | None = "medium"
    writer_web_search: StrictBool = True
    writer_timeout_seconds: float = Field(default=300, gt=0)
    paper_writer_model: str | None = None
    paper_writer_effort: str | None = None
    feed_writer_model: str | None = None
    feed_writer_effort: str | None = None
    planner_model: str | None = None
    planner_effort: str | None = "high"
    planner_timeout_seconds: float = Field(default=300, gt=0)

    experiment_model: str | None = None
    experiment_effort: str = "high"
    experiment_timeout_seconds: float = Field(default=3600, gt=0)

    brainstorm_model: str | None = None
    brainstorm_effort: str = "high"
    brainstorm_timeout_seconds: float = Field(default=600, gt=0)

    project_steward_model: str | None = None
    project_steward_effort: str | None = "medium"
    project_steward_timeout_seconds: float = Field(default=300, gt=0)

    discovery_model: str | None = None
    discovery_effort: str | None = None
    discovery_timeout_seconds: float = Field(default=5400, gt=0, allow_inf_nan=False)
    collector_timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)
    collector_light_effort: str = "medium"
    collector_deep_effort: str = "high"
    discovery_max_candidates: int = Field(default=60, ge=1, le=100)
    discovery_recent_days: int = Field(default=7, ge=1)
    evidence_model: str | None = None
    evidence_effort: str | None = None
    evidence_timeout_seconds: float = Field(default=180, gt=0)


    @field_validator("executable")
    @classmethod
    def resolve_executable(cls, value: str) -> str:
        """Resolve the CLI in PATH or the user installation used by background services.

        Explicit configured paths and custom command names keep their original meaning.
        """
        if value != "codex":
            return value
        found = shutil.which(value)
        installed = Path.home() / ".local/bin/codex"
        if found:
            return found
        if installed.is_file() and os.access(installed, os.X_OK):
            return str(installed)
        return value
