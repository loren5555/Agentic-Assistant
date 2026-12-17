"""Compose the application and register durable functions before recovery starts."""

from __future__ import annotations

from pathlib import Path
import argparse
import asyncio

from dbos import DBOS, DBOSConfig, DBOSConfiguredInstance

from assistant.workflows.tasks import review_projects as review_task
from assistant.workflows.tasks import brainstorm as brainstorm_task, dispatch as dispatch_task
from assistant.config import AssistantConfig, RuntimeSettings
from assistant.runtime.index import WorkIndex
from assistant.runtime import agent_context
from assistant.runtime.invocations import configure_invocations
from assistant.workflows.steps import review_memory as memory_steps
from assistant.runtime.serialization import ComponentSerializer
from assistant.runtime.services import Services
from assistant.workflows.steps import authoring
from assistant.workflows.steps import project_steward as project_steps
from assistant.workflows.steps import submit_proposal as proposal_steps, intake_sources as source_steps
from assistant.workflows.steps import receive_delivery as delivery_steps
from assistant.workflows.steps import select_action as routing_steps, advance_plan as planning_steps
from assistant.workflows.tasks import organize_papers as papers_task, organize_articles as articles_task
from assistant.workflows.tasks import propose_tasks as proposal_task, process_workbench as workbench_task
from assistant.workflows.tasks import reconcile_feedback as reconciliation_task, process_signals as signal_task
from assistant.workflows.tasks.recommend_papers import RecommendationWorkflows
from assistant.workflows.steps import resolution
from logger import get_logger


@DBOS.dbos_class("JobWorkflows")
class TaskWorkflows(DBOSConfiguredInstance):
    """Bind task methods under the stable DBOS class/instance identity.

    Business implementations live exclusively in workflows/tasks and workflows/steps.
    """

    def __init__(self, services: Services, proposals: WorkbenchWorkflows, research: RecommendationWorkflows,
                 index: WorkIndex, settings: RuntimeSettings) -> None:
        """Register dependencies before DBOS launches recovery.

        Args:
            services: Provider-facing capabilities.
            proposals: Item-level proposal workflows.
            research: Recommendation workflows.
            index: Local source and cursor index.
            settings: Runtime settings.
        """
        super().__init__("jobs")
        self.services = services
        self.proposals = proposals
        self.research = research
        self.index = index
        self.settings = settings

    lookup = proposal_task.lookup
    list_active = workbench_task.list_active
    read_sources = source_steps.read_sources
    intake_sources = source_steps.intake_sources
    propose_tasks = proposal_task.propose_tasks
    process_workbench = workbench_task.process_workbench
    organize_papers = papers_task.organize_papers
    organize_articles = articles_task.organize_articles
    process_signals = signal_task.process_signals
    reconcile_feedback = reconciliation_task.reconcile_feedback
    review_projects = review_task.review_projects
    select_project_reviews = review_task.select_project_reviews
    read_review_evidence = review_task.read_review_evidence
    finish_project_review = review_task.finish_project_review
    brainstorm = brainstorm_task.brainstorm
    read_brainstorm_context = brainstorm_task.read_brainstorm_context
    explore_brainstorm = brainstorm_task.explore_brainstorm
    research_brainstorm = brainstorm_task.research_brainstorm
    assess_brainstorm = brainstorm_task.assess_brainstorm
    stage_brainstorm_candidate = brainstorm_task.stage_brainstorm_candidate
    finish_brainstorm = brainstorm_task.finish_brainstorm
    dispatch = dispatch_task.dispatch


@DBOS.dbos_class("ProposalWorkflows")
class WorkbenchWorkflows(DBOSConfiguredInstance):
    """Bind shared submission and review steps for durable Workbench state."""

    def __init__(self, services: Services, index: WorkIndex, directory: Path) -> None:
        """Bind dependencies and register the stable DBOS instance name.

        Args:
            services: Lazy provider implementations.
            index: Application-owned lookup store.
            directory: Location for detailed runtime reports.
        """
        super().__init__("proposals")
        self.services = services
        self.index = index
        self.directory = directory

    submit_brainstorm_proposal = brainstorm_task.submit_brainstorm_proposal
    save_checkpoint = proposal_steps.save_checkpoint
    read_source = proposal_steps.read_source
    read_current_source = proposal_steps.read_current_source
    draft = proposal_steps.draft
    commission_source = authoring.commission_source
    apply_resolution = resolution.apply_resolution
    inspect_old_intake = resolution.inspect_old_intake
    publish_retained_intake = resolution.publish_retained_intake
    source_matches = resolution.source_matches
    resolve_source_change = resolution.resolve_source_change
    open_resolution = resolution.open_resolution
    retire_origin = resolution.retire_origin
    finish_resolution = resolution.finish_resolution
    write_manuscript = authoring.write_manuscript
    publish_manuscript = authoring.publish_manuscript
    project_steward_route = project_steps.project_steward_route
    steward_project_event = project_steps.steward_project_event
    read_project_context = project_steps.read_project_context
    plan_project_event = project_steps.plan_project_event
    apply_project_plan = project_steps.apply_project_plan
    link_project_proposal = project_steps.link_project_proposal
    apply_project_proposal_link = project_steps.apply_project_proposal_link
    brief_source = proposal_steps.brief_source
    publish_source_brief = proposal_steps.publish_source_brief
    recall_memory = agent_context.recall_memory
    review_memory = memory_steps.review_memory
    memory_evidence = memory_steps.memory_evidence
    read_role_notes = memory_steps.read_role_notes
    revise_notes = memory_steps.revise_notes
    apply_notes = memory_steps.apply_notes
    organize_source = proposal_steps.organize_source
    publish_proposal = proposal_steps.publish_proposal
    acknowledge = proposal_steps.acknowledge
    submit_proposal = proposal_steps.submit_proposal
    receive_delivery = delivery_steps.receive_delivery
    read_delivery = delivery_steps.read_delivery
    read_review = workbench_task.read_review
    select_action = routing_steps.select_action
    accept_plan = planning_steps.accept_plan
    write_result = workbench_task.write_result
    execute = workbench_task.execute
    save_result = workbench_task.save_result
    save_error = workbench_task.save_error
    check_authorization = workbench_task.check_authorization
    extract = workbench_task.extract
    publish_artifact = workbench_task.publish_artifact
    close_item = workbench_task.close_item
    review_item = workbench_task.review_item
    request_input = workbench_task.request_input
    reconcile_item = reconciliation_task.reconcile_item
    compose_task = reconciliation_task.compose_task
    apply_reconciliation = reconciliation_task.apply_reconciliation


class Application:
    """Own configuration, provider bindings, and the local DBOS lifetime.

    Attributes:
        settings: Parsed application configuration.
        services: Lazy implementations of component protocols.
        tasks: Registered complete tasks available to run and serve.
    """

    def __init__(self, settings: AssistantConfig) -> None:
        """Compose all durable instances before DBOS can recover saved work.

        Args:
            settings: Provider choices, storage paths, and enabled schedules.
        """
        self.settings = settings
        get_logger("runtime.application").debug(
            "Providers selected: proposer=%s router=%s worker=%s investigator=%s planner=%s processors=%s discovery=%s collector_deep=%s collector_light=%s.",
            settings.providers.proposer, settings.providers.router, settings.providers.worker,
            settings.providers.investigator, settings.providers.planner, settings.providers.processors, settings.providers.discovery,
            settings.runtime.recommendations.collector.deep_provider, settings.runtime.recommendations.collector.light_provider,
        )
        # New workflow semantics must never replay v0.1 checkpoints in place.
        # The old runtime remains available to the immutable v0.1 release.
        directory = Path(settings.runtime.directory).resolve() / "v2"
        index = WorkIndex(directory / "index.sqlite")
        self.services = Services(settings, index)
        proposals = WorkbenchWorkflows(self.services, index, directory)
        research = RecommendationWorkflows(self.services, index, directory, settings.runtime.recommendation_maxima)
        self.tasks = TaskWorkflows(self.services, proposals, research, index, settings.runtime)
        config: DBOSConfig = {
            "name": "assistant", "system_database_url": f"sqlite:///{directory / 'dbos.sqlite'}",
            "serializer": ComponentSerializer(),
            "log_level": "WARNING",
            "console_log_level": "WARNING",
        }
        DBOS(config=config)

    async def execute(self, options: argparse.Namespace) -> None:
        """Start the sole DBOS executor and HTTP service, then shut down orderly.

        Args:
            options: Selected command and its arguments.
        """
        from assistant.commands import serve
        from assistant.runtime import schedules

        logger = get_logger("runtime.application")
        schedules.bind(self, serving=True)
        logger.info("Starting DBOS service; unfinished compatible workflows may recover.")
        configure_invocations(Path(self.settings.runtime.directory).resolve() / "v2")
        DBOS.launch()
        try:
            await serve.run(self, options)
        finally:
            logger.info("Stopping DBOS: allowing up to 10 seconds for active workflows.")
            await asyncio.to_thread(DBOS.destroy, workflow_completion_timeout_sec=10)
            logger.info("DBOS stopped; unfinished work remains persisted for recovery.")
