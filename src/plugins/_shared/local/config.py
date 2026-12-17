"""Model settings shared by local Pydantic AI capabilities."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool

from plugins.execution.tools import RoleTools


class LocalSettings(BaseModel):
    """Configure routing and proposal drafting independently.

    Attributes:
        router_model: Routing model in provider:model format.
        router_effort: Routing reasoning effort, or None for the model default.
        timeout_seconds: Maximum duration of one routing invocation.
        proposer_model: Proposal model in provider:model format.
        proposer_effort: Proposal reasoning effort, or None for the model default.
        proposer_timeout_seconds: Maximum duration of one proposal draft.
        organizer_model: Input organization model, defaulting to the proposer model.
        organizer_effort: Override the proposer's effort when supplied.
        organizer_timeout_seconds: Maximum duration of one input organization call.
        planner_model: Planning model; None uses the configured worker model.
        planner_effort: Reasoning effort for concrete execution designs.
        planner_timeout_seconds: Maximum duration of one planning invocation.
        worker_model: Model used for self-contained approved tasks.
        worker_effort: Reasoning effort for task completion.
        worker_timeout_seconds: Maximum duration of one task invocation.
        worker_toolsets: Legacy calculator selection for pre-MCP configurations.
        curator_model: Model extracting reusable accepted outcomes.
        curator_effort: Reasoning effort for curation.
        curator_timeout_seconds: Maximum duration of one extraction.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tools: RoleTools = RoleTools()
    router_model: str
    router_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] | None = "low"
    timeout_seconds: float = 120
    proposer_model: str
    proposer_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] | None = "medium"
    proposer_timeout_seconds: float = 180
    reconciler_model: str | None = None
    reconciler_timeout_seconds: float = 180
    organizer_model: str | None = None
    organizer_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] | None = None
    organizer_timeout_seconds: float = 180
    planner_model: str | None = None
    planner_effort: str | None = "medium"
    planner_timeout_seconds: float = 180
    worker_model: str
    worker_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] | None = "low"
    worker_timeout_seconds: float = 180
    worker_toolsets: dict[Literal["calculator.local"], dict[str, object]] | None = None
    curator_model: str
    curator_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] | None = "low"
    curator_timeout_seconds: float = 180

    investigator_model: str | None = None
    investigator_effort: str | None = "medium"
    investigator_timeout_seconds: float = 300

    feed_writer_model: str = 'openai-chatgpt:gpt-6-luna'
    feed_writer_effort: str = 'medium'
    paper_writer_model: str = 'openai-chatgpt:gpt-6-luna'
    paper_writer_effort: str = 'medium'
    writer_model: str | None = None
    writer_effort: str | None = None
    writer_web_search: StrictBool = True
    writer_timeout_seconds: float = 300
    paper_writer_timeout_seconds: float | None = None
    feed_writer_timeout_seconds: float | None = None
    brief_model: str | None = None
    brief_effort: str | None = "low"
    brief_timeout_seconds: float = 180

    recommendation_model: str | None = None
    pool_candidate_timeout_seconds: float = 180
    recommendation_timeout_seconds: float = 180
