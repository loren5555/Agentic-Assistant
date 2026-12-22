"""Bind module-first plugin implementations lazily while exposing application interfaces."""

from functools import cached_property
from pathlib import Path

from assistant.config import AssistantConfig
from assistant.runtime.records import digest
from logger import get_logger
from plugins import get_plugin

from assistant.components.coordination.brainstorm.protocol import BrainstormProtocol, ResearchLibraryProtocol
from assistant.components.coordination.curator.protocol import CuratorProtocol
from assistant.components.coordination.memory_reviewer.protocol import MemoryReviewerProtocol
from assistant.components.coordination.organizer.protocol import OrganizerProtocol
from assistant.components.coordination.proposer.protocol import ProposerProtocol
from assistant.components.coordination.project_steward.protocol import ProjectStewardProtocol
from assistant.components.coordination.resolver import ResolverProtocol
from assistant.components.coordination.reconciler.protocol import ReconcilerProtocol
from assistant.components.coordination.router.protocol import RouterProtocol

from assistant.components.execution.writer.protocol import WriterProtocol
from assistant.components.execution.briefer.protocol import BriefWriterProtocol
from assistant.components.execution.investigator.protocol import InvestigatorProtocol
from assistant.components.execution.planner.protocol import PlannerProtocol
from assistant.components.execution.task_worker.protocol import TaskWorkerProtocol

from assistant.components.recommendations.discovery.protocol import DiscoveryProtocol
from assistant.components.recommendations.evidence_reader.protocol import EvidenceReaderProtocol
from assistant.components.recommendations.pool_editor.protocol import PoolEditorProtocol
from assistant.components.recommendations.recommender.protocol import RecommenderProtocol

from assistant.components.data.discovery_pool.protocol import DiscoveryPoolProtocol
from assistant.components.data.memory.protocol import MemoryProtocol
from assistant.components.data.publisher.protocol import PublisherProtocol
from assistant.components.data.research_context import ResearchContextProtocol
from assistant.components.data.research_feed.protocol import ResearchFeedProtocol
from assistant.components.data.sources.models import SourceKind
from assistant.components.data.sources.protocol import SourceProcessor
from assistant.components.data.workbench.protocol import WorkbenchProtocol


class Services:
    """Construct only capabilities used by the selected workflow.

    Attributes:
        config: Provider selections and opaque provider options.
    """

    def __init__(self, config: AssistantConfig, index=None) -> None:
        """Keep configuration without initializing models or network clients.

        Args:
            config: Application settings loaded from YAML.
        """
        self.config = config
        self.index = index
        self._processors: dict[str, SourceProcessor] = {}

    def _agent_options(self, name: str) -> dict:
        """Apply the same role selections when switching between model providers."""
        options = self.config.provider_options.get(name, {})
        return options | {"tools": self.config.provider_options.get("tools", {})}

    # Data access and destinations.

    @cached_property
    def memory(self) -> MemoryProtocol:
        """Bind the configured store to this assistant's runtime directory."""
        plugin = get_plugin("data.memory", self.config.providers.memory)
        return plugin.Memory(Path(self.config.runtime.directory).resolve() / "v2" / "memory")

    @cached_property
    def memory_reviewer(self) -> MemoryReviewerProtocol:
        plugin = get_plugin("coordination.memory_reviewer", "local")
        return plugin.MemoryReviewer(self.config.provider_options["local"])

    def processor(self, kind: SourceKind) -> SourceProcessor:
        """Resolve the adapter owning one source collection.

        Args:
            kind: Registered input role, independent of its storage provider.

        Returns:
            Lazy processor exposing the shared source contract.
        """
        if kind == "brainstorm" and kind not in self._processors:
            from plugins.data.sources.brainstorm import BrainstormProcessor
            path = Path(self.config.runtime.directory).resolve() / "v2" / "brainstorm.sqlite"
            self._processors[kind] = BrainstormProcessor(path, limit=self.config.runtime.batch_size)
        if kind not in self._processors:
            name = self.config.providers.processors
            plugin = get_plugin("data.sources", name)
            classes = {"inbox": "InboxProcessor", "todo": "TodoProcessor",
                       "notero": "NoteroProcessor", "simpread": "SimpReadProcessor",
                       "paper": "PaperProcessor", "feed": "FeedProcessor", "pool": "PoolProcessor", "interest": "InterestProcessor"}
            options = dict(self.config.provider_options[name])
            if kind == "pool":
                options["discovery_pool_data_source_id"] = self.discovery_pool.data_source_id()
            options["input_limit"] = self.config.runtime.batch_size
            self._processors[kind] = getattr(plugin, classes[kind])(options)
        return self._processors[kind]

    @cached_property
    def workspace(self):
        """Shared read-only catalog for agents making workspace-dependent decisions."""
        from plugins.data.workspace.notion import Workspace
        return Workspace(self.config.provider_options["notion"])

    @cached_property
    def workbench(self) -> WorkbenchProtocol:
        """Provide human review and report storage."""
        name = self.config.providers.workbench
        plugin = get_plugin("data.workbench", name)
        service = plugin.Workbench(self.config.provider_options[name])
        return service

    @cached_property
    def publisher(self) -> PublisherProtocol:
        """Publish accepted typed outcomes to their destination collections."""
        name = self.config.providers.publisher
        publisher = get_plugin("data.publisher", name).InformationPublisher(self.config.provider_options[name])
        if self.index and name == "notion":
            publisher.papers.record_maintenance = self.index.record_maintenance
        return publisher

    @cached_property
    def research_context(self) -> ResearchContextProtocol:
        """Provide read-only research history independently of the Project Steward."""
        from plugins.data.project_steward.context import NotionResearchContext

        return NotionResearchContext(self.config.provider_options.get("notion", {}))

    @cached_property
    def project_steward_destination(self) -> str | None:
        """Identify the pair of configured databases across a DBOS recovery."""
        options = self.config.provider_options.get("notion", {})
        projects = (options.get("projects_data_source_id") or "").strip().lower().replace("-", "")
        tasks = (options.get("tasks_data_source_id") or "").strip().lower().replace("-", "")
        return digest(f"{projects}:{tasks}") if projects and tasks else None

    @cached_property
    def project_steward_store(self):
        """Open the Project Steward store only when an eligible job requests it."""
        from plugins.data.project_steward.notion import NotionProjectSteward

        return NotionProjectSteward(self.config.provider_options["notion"])

    @cached_property
    def project_steward(self) -> ProjectStewardProtocol:
        """Bind the tool-free reasoning provider for Project Steward."""
        name = self.config.providers.project_steward
        plugin = get_plugin("coordination.project_steward", name)
        return plugin.ProjectSteward(self.config.provider_options.get(name, {}))

    @cached_property
    def feed(self) -> ResearchFeedProtocol:
        """Provide recommendation preferences and autonomous Feed publication."""
        name = self.config.providers.feed
        plugin = get_plugin("data.research_feed", name)
        service = plugin.ResearchFeed(self.config.provider_options[name])
        return service

    @cached_property
    def discovery_pool(self) -> DiscoveryPoolProtocol:
        """Provide the visible discovery cache independently from Feed storage."""
        plugin = get_plugin("data.discovery_pool", self.config.providers.discovery_pool)
        pool = plugin.DiscoveryPool(self.config.provider_options[self.config.providers.discovery_pool])
        if self.index and self.config.providers.discovery_pool == "notion":
            pool.record_maintenance = self.index.record_maintenance
        return pool

    @cached_property
    def recommendation_tags(self):
        """Share a single catalog across Pool, Feed and Papers."""
        name = self.config.providers.discovery_pool
        plugin = get_plugin("data.recommendation_tags", name)
        return plugin.RecommendationTags(self.config.provider_options[name])

    @cached_property
    def research_library(self) -> ResearchLibraryProtocol:
        """Read the research seed and a bounded selection of related knowledge."""
        plugin = get_plugin("coordination.brainstorm", "notion")
        return plugin.ResearchLibrary(self.config.provider_options["notion"],
                                      cursor_path=Path(self.config.runtime.directory).resolve() / "v2" / "brainstorm.sqlite")

    @cached_property
    def brainstorm(self) -> BrainstormProtocol:
        """Explore private research context and public evidence with Codex."""
        name = self.config.providers.brainstorm
        plugin = get_plugin("coordination.brainstorm", name)
        if name != "codex":
            return plugin.Brainstorm(self.config.provider_options.get(name, {}))
        return plugin.Brainstorm(self._agent_options(name), research_options=self._research_options())

    # Coordination roles.

    @cached_property
    def organizer(self) -> OrganizerProtocol:
        """Provide shared source interpretation without publication effects."""
        name = self.config.providers.organizer
        return get_plugin("coordination.organizer", name).InformationOrganizer(self.config.provider_options[name])

    @cached_property
    def proposer(self) -> ProposerProtocol:
        """Provide item-level proposal drafting."""
        name = self.config.providers.proposer
        plugin = get_plugin("coordination.proposer", name)
        service = plugin.Proposer(self.config.provider_options[name], workspace=self.workspace,
                                  research_context=self.research_context)
        return service

    @cached_property
    def router(self) -> RouterProtocol:
        """Provide executable action selection."""
        name = self.config.providers.router
        plugin = get_plugin("coordination.router", name)
        service = plugin.DecisionRouter(self.config.provider_options[name])
        return service

    @cached_property
    def resolver(self) -> ResolverProtocol:
        return get_plugin("coordination.resolver", "local").Resolver(self.config.provider_options["local"])

    @cached_property
    def reconciler(self) -> ReconcilerProtocol:
        """Provide task composition while workflows own review transitions."""
        name = self.config.providers.reconciler
        return get_plugin("coordination.reconciler", name).TaskReconciler(self.config.provider_options[name])

    @cached_property
    def curator(self) -> CuratorProtocol:
        """Provide extraction without controlling workflow progression."""
        name = self.config.providers.curator
        plugin = get_plugin("coordination.curator", name)
        service = plugin.Curator(self.config.provider_options[name], workspace=self.workspace)
        return service

    # Delegated execution capabilities.

    @cached_property
    def planner(self) -> PlannerProtocol:
        """Provide tool-free planning as a separately approved capability."""
        name = self.config.providers.planner
        return get_plugin("execution.planner", name).Planner(self.config.provider_options[name])

    @cached_property
    def worker(self) -> TaskWorkerProtocol:
        """Provide approved supplied-material task completion."""
        name = self.config.providers.worker
        plugin = get_plugin("execution.task_worker", name)
        service = plugin.TaskWorker(self._agent_options(name))
        return service

    @cached_property
    def direct_answer(self) -> TaskWorkerProtocol:
        """Answer an approved question through Codex."""
        from plugins.execution.task_worker.direct_answer import DirectAnswerWorker
        return DirectAnswerWorker(self.config.provider_options.get("codex", {}))

    @cached_property
    def experiment(self) -> TaskWorkerProtocol:
        """Delegate qualified experiments to the native Codex CLI in a persistent workspace."""
        from plugins.execution.task_worker.codex import ExperimentWorker
        return ExperimentWorker(self.config.provider_options.get("codex", {}),
                                Path(self.config.runtime.directory).resolve() / "v2" / "experiments")

    @cached_property
    def investigator(self) -> InvestigatorProtocol:
        """Provide public-source investigation through a replaceable plugin."""
        name = self.config.providers.investigator
        plugin = get_plugin("execution.investigator", name)
        if name not in {"codex", "local"}:
            return plugin.Investigator(self.config.provider_options.get(name, {}))
        return plugin.Investigator(self._agent_options(name), research_options=self._research_options())

    def _research_options(self):
        """Pass source settings separately from model configuration and prompts."""
        return {"arxiv": self.config.provider_options.get("arxiv", {}), "aminer_api_key": self.aminer_api_key}

    @property
    def aminer_api_key(self) -> str:
        from plugins._shared.aminer import configured_key
        return configured_key(self.config.provider_options.get("aminer", {}))

    @cached_property
    def literature_investigator(self) -> InvestigatorProtocol:
        plugin = get_plugin("execution.investigator", "aminer")
        return plugin.Investigator(self.config.provider_options.get("aminer", {}))

    @cached_property
    def writer(self) -> WriterProtocol:
        """Author all durable output using the configured writing model."""
        name = self.config.providers.writer or self.config.providers.briefs
        artist = self.config.providers.illustrator
        if name == "codex":
            options = self._agent_options(name)
            if artist != "codex" and "illustrate" in options["tools"].get("writer", ["illustrate"]):
                raise ValueError("Codex Writer requires the Codex Illustrator for illustrate")
            return get_plugin("execution.writer", name).Writer(options)
        illustrator = get_plugin("execution.illustrator", artist).Illustrator(self.config.provider_options.get(artist, {}))
        return get_plugin("execution.writer", name).Writer(self.config.provider_options[name], illustrator=illustrator)

    @cached_property
    def briefs(self) -> BriefWriterProtocol:
        """Provide the historical Briefer for durable step replay."""
        name = self.config.providers.briefs
        plugin = get_plugin("execution.briefer", name)
        service = plugin.Briefer(self.config.provider_options[name])
        return service

    @cached_property
    def direction_proposer(self) -> TaskWorkerProtocol:
        """Develop directions as approved execution, not autonomous interest edits."""
        name = self.config.providers.direction_proposer
        return get_plugin("execution.direction_proposer", name).DirectionProposer(self.config.provider_options[name])

    # Autonomous newspaper capabilities.

    def collector(self, mode: str, *, tracking: bool = False):
        """Keep legacy provider selection while new watch briefs require one Codex session."""
        policy = self.config.runtime.recommendations.collector
        if mode == "deep":
            name = policy.deep_provider
        elif mode == "light":
            name = policy.light_provider
        else:
            raise ValueError(f"Unknown collection mode: {mode}")
        if tracking:
            name = "codex"
        plugin = get_plugin("recommendations.collector", name)
        options = self.config.provider_options.get(name, {})
        source_options = self.config.provider_options.get("arxiv", {})
        if name == "local":
            web_collector = None
            web_error = ""
            if "codex" in self.config.provider_options:
                try:
                    web = get_plugin("recommendations.collector", "codex")
                    web_collector = web.Collector(self._agent_options("codex"), source_options)
                except (ImportError, ValueError) as error:
                    web_error = f"Codex web collection could not be configured ({type(error).__name__})."
                    get_logger("runtime.services").warning(web_error)
            return plugin.Collector(options, source_options, aminer_api_key=self.aminer_api_key,
                                    web_collector=web_collector, web_error=web_error)
        if name != "codex":
            return plugin.Collector(options, source_options)
        return plugin.Collector(self._agent_options(name), source_options, aminer_api_key=self.aminer_api_key)

    @cached_property
    def focused_ideas(self):
        """Read paper watches from the configured Ideas data source."""
        from plugins.data.research_feed.focused_ideas import FocusedIdeas
        return FocusedIdeas(self.config.provider_options.get("notion", {}))

    @cached_property
    def focused_dashboard(self):
        """Use the configured Notion Dashboard for focused editions when enabled."""
        from plugins.data.research_feed.focused_dashboard import FocusedDashboard
        options = self.config.provider_options.get("notion", {})
        page_id = options.get("focused_dashboard_page_id")
        return FocusedDashboard(options.get("token", ""), page_id) if page_id else None

    @cached_property
    def focused_research_feed(self):
        """Bind the dedicated Notion archive when its data source is configured."""
        from plugins.data.research_feed.focused_research_feed import FocusedResearchFeed
        options = self.config.provider_options.get("notion", {})
        data_source_id = options.get("focused_research_feed_data_source_id")
        return FocusedResearchFeed(options.get("token", ""), data_source_id) if data_source_id else None

    async def extract_tracking_topics(self, context):
        """Replay historical tool-free topic steps from pre-context workflows."""
        from plugins._shared.codex.config import CodexSettings
        from plugins.recommendations.collector.topics import extract_tracking_topics
        timeout = CodexSettings.model_validate(self._agent_options("codex")).discovery_timeout_seconds
        return await extract_tracking_topics(context, self.config.provider_options["local"], timeout)

    @cached_property
    def focused_arxiv(self):
        """Reuse the public metadata adapter across focused searches."""
        from plugins.recommendations.sources.arxiv import ArxivSource
        return ArxivSource(self.config.provider_options.get("arxiv", {}))

    @cached_property
    def discovery(self) -> DiscoveryProtocol:
        """Provide date-aware public candidate search or explicit offline fixtures."""
        name = self.config.providers.discovery
        plugin = get_plugin("recommendations.discovery", name)
        service = plugin.Discovery() if name == "demo" else plugin.Discovery(self.config.provider_options[name])
        return service

    @cached_property
    def evidence(self) -> EvidenceReaderProtocol:
        """Provide the material actually read for a candidate."""
        name = self.config.providers.evidence
        plugin = get_plugin("recommendations.evidence_reader", name)
        service = plugin.EvidenceReader() if name == "demo" else plugin.EvidenceReader(self.config.provider_options[name])
        return service

    @cached_property
    def pool_editor(self) -> PoolEditorProtocol:
        """Bind display preparation to the existing local recommendation settings."""
        name = self.config.providers.recommender
        if name == "demo":
            raise ValueError("Pool editing is unavailable in offline recommendation demos")
        plugin = get_plugin("recommendations.pool_editor", name)
        return plugin.PoolEditor(self.config.provider_options[name])

    @cached_property
    def recommender(self) -> RecommenderProtocol:
        """Provide evidence-grounded recommendation assessment."""
        name = self.config.providers.recommender
        plugin = get_plugin("recommendations.recommender", name)
        if name == "demo":
            service = plugin.Recommender()
        else:
            service = plugin.Recommender(self.config.provider_options[name])
        return service

    @cached_property
    def fixture_recommender(self) -> RecommenderProtocol:
        """Provide fixed assessment for explicitly synthetic evidence."""
        plugin = get_plugin("recommendations.recommender", "demo")
        service = plugin.Recommender()
        return service
