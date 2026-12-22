"""Read service providers and their settings from application configuration."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from yaml import safe_load


DEFAULTS_FILE = Path(__file__).with_name("config.defaults.yaml")
PRIVATE_FILE = Path(__file__).with_name("config.yaml")


class ProviderSettings(BaseModel):
    """Select the providers implementing the application's external capabilities.

    Attributes:
        processors: Provider owning independent source extraction and writeback.
        organizer: Shared source understanding and information organization.
        project_steward: Codex project reasoning when the Notion pair is configured.
        reconciler: Deterministic human feedback interpretation.
        router: Provider package exposing the decision service.
        investigator: Provider package exposing read-only question investigation.
        proposer: Provider package managing proposals.
        workbench: Provider package storing reports and reading their sources.
        worker: Provider completing self-contained approved tasks.
        curator: Provider finalizing human-accepted results.
        publisher: Provider storing accepted typed information products.
        discovery_pool: Provider storing broad recent research discoveries.
        direction_proposer: Capability developing research direction proposals.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    brainstorm: str = "codex"
    router: str
    investigator: str
    proposer: str = "local"
    workbench: str = "notion"
    worker: str = "local"
    curator: str = "local"
    writer: str | None = None
    illustrator: str = "codex"
    briefs: str = "local"
    feed: str = "notion"
    discovery_pool: str = "notion"
    discovery: str = "demo"
    evidence: str = "demo"
    recommender: str = "local"
    processors: str = "notion"
    organizer: str = "local"
    project_steward: Literal["codex"] = "codex"
    memory: str = "local"
    reconciler: str = "local"
    publisher: str = "notion"
    direction_proposer: str = "local"
    planner: str = "local"


class CollectorSettings(BaseModel):
    """Configure acquisition intensity for exploration and tracking."""

    deep_provider: str = "codex"
    light_provider: str = "codex"
    deep_weekday: int = Field(default=6, ge=0, le=6)
    max_queries: int = Field(default=6, ge=1, le=20)
    deep_max_queries: int = Field(default=20, ge=1, le=20)
    max_candidates: int = Field(default=40, ge=1, le=100)
    context_pool_size: int = Field(default=30, ge=1, le=100)
    frontier_days: int = Field(default=90, ge=1)

    def query_budget(self, mode: str) -> int:
        """Return the shared Web and scholarly search allowance for one session."""
        if mode == "light":
            return self.max_queries
        if mode == "deep":
            return self.deep_max_queries
        raise ValueError(f"Unknown collection mode: {mode}")


class RecommendationSettings(BaseModel):
    """Configure newspaper cache size and exploratory editorial coverage.

    Attributes:
        pool_size: Recent visible cache capacity; explicit likes are preserved.
        focused_target_count: Preferred daily article count across watched Ideas.
        minimum_count: Soft daily Research Feed target guiding screening and refill.
        selected_count: Hard maximum selected entries in a daily edition.
        reading_budget: Maximum shortlisted candidates to read per edition.
        exploration: Long-term target weights across core and exploratory fields.
    """

    pool_size: int = Field(default=100, ge=10, le=500)
    focused_target_count: int = Field(default=5, ge=1, le=7)
    minimum_count: int = Field(default=10, ge=1, le=12)
    selected_count: int = Field(default=12, ge=1, le=12)
    reading_budget: int = Field(default=15, ge=1, le=50)
    exploration: dict[str, float] = Field(default_factory=lambda: {
        "Core": .4, "Broader": .3, "Neighboring": .2, "Cross-disciplinary": .1,
    })
    ages: dict[str, float] = Field(default_factory=lambda: {
        "week": .05, "month": .15, "quarter": .20, "half_year": .15,
        "year": .15, "three_years": .15, "older": .15,
    })
    coverage_days: int = Field(default=90, ge=1)
    collector: CollectorSettings = Field(default_factory=CollectorSettings)

    @model_validator(mode="after")
    def validate_distribution(self):
        """Require recognizable, nonnegative weights with a positive total."""
        from assistant.components.recommendations.discovery.models import BREADTHS
        from assistant.components.recommendations.collector.policy import AGES
        for weights, names in ((self.exploration, BREADTHS), (self.ages, AGES)):
            if set(weights) != set(names) or any(v < 0 for v in weights.values()) or sum(weights.values()) <= 0:
                raise ValueError(f"Distribution must contain nonnegative weights for {names}, with a positive total")
        if self.minimum_count > self.selected_count:
            if "minimum_count" in self.model_fields_set:
                raise ValueError("minimum_count cannot exceed selected_count")
            self.minimum_count = self.selected_count
        return self


class ServiceSettings(BaseModel):
    """Configure the single-host execution service and its CLI clients.

    Attributes:
        port: Loopback HTTP port shared by serve and CLI requests.
    """

    model_config = ConfigDict(extra="forbid")
    port: int = Field(default=8765, ge=1024, le=65535)


class ScheduleSettings(BaseModel):
    """Persist one job's recurrence, time zone and enabled state."""

    model_config = ConfigDict(extra="forbid")
    cron: str = Field(min_length=1, max_length=160)
    timezone: str = "Asia/Shanghai"
    enabled: bool = True

    @model_validator(mode="after")
    def validate_schedule(self):
        """Use six second-first fields and require an actual future occurrence."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from croniter import croniter

        if len(self.cron.split()) != 6:
            raise ValueError(
                "Use six cron fields: second minute hour day month weekday"
            )
        try:
            zone = ZoneInfo(self.timezone)
            iterator = croniter(
                self.cron,
                datetime.now(zone),
                second_at_beginning=True,
                max_years_between_matches=8,
            )
            iterator.get_next(datetime)
        except Exception as error:
            raise ValueError(
                "Invalid cron/timezone or no occurrence within eight years"
            ) from error
        return self


def schedule_settings(value: str | ScheduleSettings) -> ScheduleSettings:
    """Normalize the compact YAML form for runtime and browser consumers."""
    return ScheduleSettings(cron=value) if isinstance(value, str) else value


class RuntimeSettings(BaseModel):
    """Configure local durability and explicitly opt into recurring jobs.

    Attributes:
        directory: Local directory for databases and reports.
        batch_size: Maximum raw capture records per manual pass.
        schedules: Enabled job names and cron expressions; empty means manual only.
        recommendations: Initial newspaper topics, pool size and exploratory mix.
        recommendation_maxima: Optional per-category caps, never output quotas.
        service: Local HTTP service endpoint used by serve and CLI clients.
    """

    directory: str = "data/assistant"
    batch_size: int = 20
    schedules: dict[str, str | ScheduleSettings] = Field(default_factory=dict)
    recommendations: RecommendationSettings = Field(
        default_factory=RecommendationSettings
    )
    recommendation_maxima: dict[str, int] = Field(default_factory=dict)
    service: ServiceSettings = Field(default_factory=ServiceSettings)


class AssistantConfig(BaseModel):
    """Complete configuration consumed by the application entry.

    Attributes:
        providers: Provider selections for the application's capabilities.
        provider_options: Opaque options keyed by provider package name. Each
            provider interprets and validates its own settings when opened.
        runtime: Local persistence, batching, and explicitly enabled schedules.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    _source: Path | None = PrivateAttr(default=None)

    providers: ProviderSettings
    provider_options: dict[str, dict[str, object]]
    runtime: RuntimeSettings = RuntimeSettings()

    @model_validator(mode="after")
    def check_project_steward_destinations(self):
        notion = self.provider_options.get("notion", {})
        ids = [notion.get("projects_data_source_id"), notion.get("tasks_data_source_id")]
        if any(value is not None and not isinstance(value, str) for value in ids):
            raise ValueError("Project Steward Notion data source IDs must be strings")
        if sum(bool(value and value.strip()) for value in ids) == 1:
            raise ValueError("Configure both notion.projects_data_source_id and notion.tasks_data_source_id to enable Project Steward")
        return self


def parse_config(content: bytes | str) -> dict:
    """Read a configuration mapping, accepting empty or comment-only files."""
    document = safe_load(content)
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise ValueError("Configuration must be a YAML mapping")
    return document


def _merge(defaults: dict, overrides: dict) -> dict:
    """Overlay mappings recursively, replacing lists and scalar values in full."""
    merged = defaults.copy()
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(defaults.get(key), dict):
            value = _merge(defaults[key], value)
        merged[key] = value
    return merged


def schedule_plan(path: Path, overrides: dict, defaults: dict) -> dict:
    """Use the complete private selection or the standard installation's plan."""
    runtime = overrides.get("runtime", {})
    if not isinstance(runtime, dict):
        raise ValueError("runtime must be a mapping")
    if "schedules" in runtime:
        plan = runtime["schedules"]
        if not isinstance(plan, dict):
            raise ValueError("runtime.schedules must be a mapping")
        return plan
    notion = overrides.get("notion")
    token = notion.get("token") if isinstance(notion, dict) else None
    if path == PRIVATE_FILE.resolve() and isinstance(token, str) and token.strip():
        return defaults["runtime"].get("schedules", {})
    return {}


def merged_config(path: Path, overrides: dict) -> dict:
    """Apply shared options and the schedule policy to one private snapshot."""
    defaults = parse_config(DEFAULTS_FILE.read_bytes())
    # A schedule table is a complete selection. Inheriting extra entries would
    # start unrequested jobs, including when an operator explicitly chooses {}.
    plan = schedule_plan(path, overrides, defaults)
    defaults["runtime"].pop("schedules", None)

    # A legacy cap alone also bounds the inherited target. Keep explicit
    # target/cap conflicts distinguishable during RecommendationSettings validation.
    recommendations = overrides.get("runtime", {}).get("recommendations", {})
    if isinstance(recommendations, dict) and "selected_count" in recommendations:
        defaults["runtime"]["recommendations"].pop("minimum_count", None)

    # The legacy calculator selection remains authoritative without tools.worker.
    local = overrides.get("local")
    if isinstance(local, dict) and local.get("worker_toolsets") is not None:
        defaults["tools"].pop("worker", None)
    document = _merge(defaults, overrides)
    document["runtime"]["schedules"] = plan
    return document


def load_settings(path: str | Path | None = None) -> AssistantConfig:
    """Load packaged defaults with exactly one private override file.

    Args:
        path: An explicit override must exist. Omit to use optional config.yaml.

    Returns:
        Provider selections and options, without initializing any services.
    """

    config_file = (Path(path) if path is not None else PRIVATE_FILE).resolve()
    if config_file == DEFAULTS_FILE.resolve():
        raise ValueError("The shared defaults cannot be used as a private override")
    try:
        raw = config_file.read_bytes()
    except FileNotFoundError:
        if path is not None:
            raise
        raw = b""
    document = merged_config(config_file, parse_config(raw))

    # Keep the existing YAML layout: providers selects packages, and the other
    # top-level sections belong to those packages rather than to the Assistant.
    providers = document.pop("providers")
    runtime = document.pop("runtime", {})
    assistant_config = AssistantConfig(
        providers=providers,
        provider_options=document,
        runtime=runtime,
    )
    assistant_config._source = config_file
    return assistant_config
