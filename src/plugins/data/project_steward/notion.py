"""Read existing Projects and append durable Project Steward decisions in Notion."""

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
import re
from typing import get_args
from unicodedata import normalize

from notion_client.errors import APIResponseError
from pydantic import BaseModel, Field

from assistant.components.coordination.project_steward.models import (
    NewProject,
    ProjectContext,
    ProjectContextChanged,
    ProjectContribution,
    ProjectEvent,
    ProjectPlan,
    ProjectSnapshot,
    ProjectStatus,
    ProjectTask,
    ProjectTaskSnapshot,
    ProjectType,
    ReviewSourceChanged,
    TaskPriority,
    TaskStatus,
)
from plugins._shared.notion.catalog import terms
from plugins._shared.notion.client import Client
from plugins._shared.notion.markdown import page_markdown
from plugins.data.sources.notion import plain_text

from .cards import CARD_FIELDS, card_updates
from .context import excerpt
from .review import ReviewLibrary
from .links import (
    ArtifactLink, artifact_links, block_references, durable_markdown, markdown_references,
    notion_page_id, paragraph, reference, review_key, rich_text, uuid,
)


_KEY = "Steward Key"
_DUE_DATE = "Due Date"
_PROJECT_FIELDS = {"Name": "title", "Goal": "rich_text", "Status": "select", "Type": "select"}
_TASK_FIELDS = {"Name": "title", "Description": "rich_text", "Project": "relation", "Priority": "select", "Status": "select"}
_PROJECT_OPTIONS = {"Status": get_args(ProjectStatus), "Type": get_args(ProjectType)}
_TASK_OPTIONS = {"Status": get_args(TaskStatus), "Priority": get_args(TaskPriority)}
_SORT_RECENT = [{"timestamp": "last_edited_time", "direction": "descending"}]
_CATALOG_LIMIT = 100
_PROJECT_LIMIT = 16
_BODY_LIMIT = 12_000
_TASK_LIMIT = 30
_TASK_DESCRIPTION_LIMIT = 2_000
_BLOCK_LIMIT = 2_000
_LINEAGE_LIMIT = 8


class ProjectWriteConflict(RuntimeError):
    """A partially applied plan or ambiguous destination needs reconciliation."""


class ProjectWriteResult(BaseModel):
    project_ids: list[str] = Field(default_factory=list)
    project_urls: list[str] = Field(default_factory=list)
    new_project_id: str | None = None
    task_id: str | None = None
    task_url: str | None = None


@dataclass
class _ProjectUpdateState:
    blocks: list[dict]
    linked_by_decision: set[str]
    progress_present: bool


def _title_key(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().split())


def _selected(properties: dict, name: str, options: dict) -> str | None:
    value = (properties.get(name, {}).get("select") or {}).get("name")
    return value if value in options[name] else None


def _stored_date(properties: dict) -> date | None:
    start = (properties.get(_DUE_DATE, {}).get("date") or {}).get("start")
    return date.fromisoformat(start[:10]) if start else None


def _in_collection(page: dict, data_source_id: str) -> bool:
    return _present(page) and uuid(page.get("parent", {}).get("data_source_id")) == data_source_id


def _present(page: dict) -> bool:
    return page.get("object") == "page" and not (page.get("archived") or page.get("is_archived") or page.get("in_trash"))


def _stable_key(event: ProjectEvent) -> str:
    if event.phase == "review":
        return review_key(event.page_id)
    return "project-steward:" + sha256(event.event_id.encode()).hexdigest()


def _links(event: ProjectEvent, change: ProjectContribution) -> tuple[ArtifactLink, ...]:
    """Associate only selected review sources and never link a Project to itself."""
    if event.phase == "review":
        labels = {"workbench": "提案", "knowledge": "知识笔记", "paper": "论文", "spark": "线索"}
        seed = event.review_seed
        links = [ArtifactLink(seed.page_id, "Idea")] if seed.collection == "idea" else []
        links.extend(ArtifactLink(note.page_id, labels[note.collection])
                     for note in event.evidence if note.page_id in change.evidence_ids)
        return tuple(links)
    related_urls = tuple(event.source_links[:_LINEAGE_LIMIT]) if event.phase == "saved" else ()
    return artifact_links(event.page_id, event.source_url, event.output_url, related_urls)


def _relation_filter(project_id: str) -> dict:
    return {"property": "Project", "relation": {"contains": project_id}}


def _primary_project_ids(task: dict) -> list[str]:
    relation = task["properties"]["Project"]
    return [] if relation.get("has_more") else [uuid(item["id"]) for item in relation["relation"]]


def _revision(payload: object) -> str:
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class NotionProjectSteward:
    """Own the Project and Task reads and writes authorized for this integration."""

    def __init__(self, options: Mapping[str, object]):
        self.token = str(options["token"])
        self.reviews = ReviewLibrary(options)
        self.projects_id = uuid(str(options.get("projects_data_source_id") or ""))
        self.tasks_id = uuid(str(options.get("tasks_data_source_id") or ""))
        if not self.projects_id or not self.tasks_id or self.projects_id == self.tasks_id:
            raise ValueError("Configure distinct Notion Projects and Tasks data source IDs")

    def setup_schema(self) -> None:
        """Validate the user's existing collections and add only missing Steward fields."""
        with Client(auth=self.token) as client:
            self._schema(client, setup=True)

    def _schema(self, client: Client, *, setup: bool = False) -> None:
        projects = client.data_sources.retrieve(data_source_id=self.projects_id)["properties"]
        tasks = client.data_sources.retrieve(data_source_id=self.tasks_id)["properties"]
        project_extensions = {_KEY: "rich_text"}
        if setup:
            project_extensions.update(CARD_FIELDS)
        schemas = (
            ("Projects", self.projects_id, projects, _PROJECT_FIELDS, _PROJECT_OPTIONS, project_extensions),
            ("Tasks", self.tasks_id, tasks, _TASK_FIELDS, _TASK_OPTIONS, {_KEY: "rich_text", _DUE_DATE: "date"}),
        )
        for name, _, properties, fields, options, extensions in schemas:
            for field, kind in {**fields, **extensions}.items():
                if setup and field in extensions and field not in properties:
                    continue
                if properties.get(field, {}).get("type") != kind:
                    raise ValueError(f"Notion {name} requires property {field} of type {kind}")
            for field, choices in options.items():
                actual = {option["name"] for option in properties[field]["select"]["options"]}
                if missing := set(choices) - actual:
                    raise ValueError(f"Notion {name} is missing {field} choices: {', '.join(sorted(missing))}")
        if uuid(tasks["Project"]["relation"].get("data_source_id")) != self.projects_id:
            raise ValueError("Notion Tasks Project relation must point to the configured Projects data source")

        updated = False
        if setup:
            for _, data_source_id, properties, _, _, extensions in schemas:
                missing = {field: {kind: {}} for field, kind in extensions.items() if field not in properties}
                if missing:
                    client.data_sources.update(data_source_id=data_source_id, properties=missing)
                    updated = True
        if updated:
            self._schema(client)
            saved = client.data_sources.retrieve(data_source_id=self.projects_id)["properties"]
            if any(saved.get(field, {}).get("type") != kind for field, kind in CARD_FIELDS.items()):
                raise ValueError("Projects Gallery fields failed schema readback")

    def read_context(self, event: ProjectEvent) -> ProjectContext:
        """Load current Project bodies and their actual related Tasks within explicit limits."""
        with Client(auth=self.token) as client:
            self._schema(client)
            batch = client.data_sources.query(
                data_source_id=self.projects_id, sorts=_SORT_RECENT, page_size=_CATALOG_LIMIT, result_type="page",
            )
            pages = {uuid(page["id"]): page for page in batch["results"] if _in_collection(page, self.projects_id)}
            lineage = [event.page_id, event.source_url, event.output_url, *event.source_links[:_LINEAGE_LIMIT]]
            refs, refs_truncated = self._project_refs(client, event.originating_project_ids, lineage)
            if event.phase == "review":
                if prior := self._find_key(client, self.projects_id, _stable_key(event)):
                    refs.add(uuid(prior["id"]))
            for project_id in refs:
                if project_id in pages:
                    continue
                page = self._retrieve_visible(client, project_id)
                if page and _in_collection(page, self.projects_id):
                    pages[project_id] = page

            event_terms = set(terms(f"{event.title} {event.goal or ''} {event.text[:_BODY_LIMIT]}"))
            limit = _PROJECT_LIMIT
            if event.phase == "review":
                limit = 5
                if event.review_seed.collection == "project":
                    pages = {key: page for key, page in pages.items() if key == event.page_id}
                    if event.page_id not in pages:
                        raise ProjectContextChanged("The project under review is no longer visible")
                    if pages[event.page_id]["last_edited_time"] != event.review_seed.revision:
                        raise ReviewSourceChanged("Project changed since evidence lookup")
            if len(pages) > limit:
                def rank(item: tuple[str, dict]) -> tuple:
                    project_id, page = item
                    properties = page["properties"]
                    title_terms = set(terms(plain_text(properties["Name"])))
                    goal_terms = set(terms(plain_text(properties["Goal"])))
                    relevance = 4 * len(event_terms & title_terms) + len(event_terms & goal_terms)
                    active = _selected(properties, "Status", _PROJECT_OPTIONS) in ("Active", "Planning")
                    return project_id in refs, relevance, active, page["last_edited_time"]

                candidates = sorted(pages.items(), key=rank, reverse=True)
            else:
                candidates = list(pages.items())
            artifact_refs = {ref for value in lineage if (ref := reference(value))}
            projects = [
                self._snapshot(client, page, project_id in refs, artifact_refs, include_tasks=event.phase != "review")
                for project_id, page in candidates[:limit]
            ]
        return ProjectContext(
            event=event,
            projects=projects,
            projects_truncated=refs_truncated or len(event.source_links) > _LINEAGE_LIMIT
            or batch["has_more"] or len(pages) > limit,
        )

    def _project_refs(
        self, client: Client, project_ids: list[str], lineage: list[str | None],
    ) -> tuple[set[str], bool]:
        ordered_refs = dict.fromkeys(
            project_id for value in project_ids if (project_id := notion_page_id(value))
        )
        truncated = False
        artifacts = dict.fromkeys(artifact_id for value in lineage if (artifact_id := notion_page_id(value)))
        for artifact_id in artifacts:
            page = self._retrieve_visible(client, artifact_id)
            if not page:
                continue
            if _in_collection(page, self.projects_id):
                ordered_refs[artifact_id] = None
            for name, prop in page["properties"].items():
                if prop.get("type") != "relation" or name.casefold() not in {"project", "projects"}:
                    continue
                relations = prop["relation"]
                if prop.get("has_more"):
                    response = client.pages.properties.retrieve(
                        page_id=artifact_id, property_id=prop["id"], page_size=_PROJECT_LIMIT + 1,
                    )
                    relations = [item["relation"] for item in response["results"]]
                    truncated |= response["has_more"]
                ordered_refs.update(dict.fromkeys(ref for item in relations if (ref := uuid(item["id"]))))
        return set(list(ordered_refs)[:_PROJECT_LIMIT]), truncated or len(ordered_refs) > _PROJECT_LIMIT

    @staticmethod
    def _retrieve_visible(client: Client, page_id: str) -> dict | None:
        try:
            page = client.pages.retrieve(page_id=page_id)
        except APIResponseError as exc:
            if exc.status == 404:
                return None
            raise
        return page if _present(page) else None

    def _snapshot(
        self, client: Client, page: dict, explicit: bool = False, references: set[str] | None = None,
        *, exclude_task_id: str | None = None, include_tasks: bool = True,
    ) -> ProjectSnapshot:
        project_id = uuid(page["id"])
        properties = page["properties"]
        content = client.pages.retrieve_markdown(page_id=project_id)
        markdown = content["markdown"]
        markdown_incomplete = content["truncated"] or bool(content["unknown_block_ids"]) or "<unknown " in markdown
        if references and markdown_incomplete and len(content["unknown_block_ids"]) <= 8 and markdown.count("<unknown ") <= 8:
            try:
                markdown = page_markdown(client, project_id)
            except (APIResponseError, ValueError):
                pass
            else:
                markdown_incomplete = False
        response = client.data_sources.query(
            data_source_id=self.tasks_id, sorts=_SORT_RECENT, page_size=_TASK_LIMIT + 2,
            result_type="page", filter=_relation_filter(project_id),
        ) if include_tasks else {"results": [], "has_more": False}
        tasks = [
            task for task in response["results"]
            if _in_collection(task, self.tasks_id) and uuid(task["id"]) != exclude_task_id
        ]
        tasks_truncated = not include_tasks or response["has_more"] or len(tasks) > _TASK_LIMIT
        tasks = tasks[:_TASK_LIMIT]
        title = plain_text(properties["Name"])
        goal = plain_text(properties["Goal"])
        status = _selected(properties, "Status", _PROJECT_OPTIONS)
        kind = _selected(properties, "Type", _PROJECT_OPTIONS)
        task_snapshots = []
        revision_tasks = []
        for task in tasks:
            task_properties = task["properties"]
            description = plain_text(task_properties["Description"])
            if len(description) > _TASK_DESCRIPTION_LIMIT:
                tasks_truncated = True
            task_snapshots.append(ProjectTaskSnapshot(
                task_id=uuid(task["id"]),
                title=plain_text(task_properties["Name"]),
                description=description[:_TASK_DESCRIPTION_LIMIT],
                status=_selected(task_properties, "Status", _TASK_OPTIONS),
                priority=_selected(task_properties, "Priority", _TASK_OPTIONS),
                due_date=_stored_date(task_properties),
            ))
            revision_tasks.append((task["id"], task["last_edited_time"], description, task_snapshots[-1].model_dump(mode="json")))

        text_truncated = len(markdown) > _BODY_LIMIT or markdown_incomplete
        referenced = markdown_references(markdown) if references else set()
        return ProjectSnapshot(
            project_id=project_id, title=title, goal=goal, url=page.get("url"), status=status, type=kind,
            text=excerpt(markdown, _BODY_LIMIT), tasks=task_snapshots, text_truncated=text_truncated,
            tasks_truncated=tasks_truncated, explicitly_associated=explicit or bool(referenced & (references or set())),
            revision=(
                _revision((title, goal, status, kind, sorted(revision_tasks), tasks_truncated))
                + ":" + _revision((page["last_edited_time"], durable_markdown(content["markdown"]),
                                   content["truncated"], sorted(content["unknown_block_ids"])))
            ),
        )

    def apply_plan(self, context: ProjectContext, plan: ProjectPlan) -> ProjectWriteResult:
        """Recheck selected Projects and reconcile successful writes before replaying a plan."""
        plan.validate_against(context)
        if not (plan.updates or plan.new_project or plan.task):
            return ProjectWriteResult()
        event = context.event
        key = _stable_key(event)
        changes = [*plan.updates, *([plan.new_project] if plan.new_project else [])]
        if any(not _links(event, change) for change in changes) and event.phase != "review":
            raise ValueError("Project associations require a durable source or result link")

        with Client(auth=self.token) as client:
            self._schema(client)
            if event.phase == "review" and not self.reviews.current(client, event):
                raise ReviewSourceChanged("Review material changed. Run review-projects with fresh evidence.")
            new = self._find_key(client, self.projects_id, key) if plan.new_project else None
            task = self._find_key(client, self.tasks_id, key) if plan.task else None
            owned_task_id = uuid(task["id"]) if task else None
            snapshots = {project.project_id: project for project in context.projects}
            updates = {update.project_id: update for update in plan.updates}
            task_target = plan.task.project_id if plan.task else None
            selected = dict.fromkeys([*updates, *([task_target] if task_target else [])])
            pages = {}
            pending = {}
            changed = []
            superseded = set()
            partly_applied = bool(new or task)
            for project_id in selected:
                page = self._retrieve_visible(client, project_id)
                if not page or not _in_collection(page, self.projects_id):
                    changed.append(project_id)
                    continue
                pages[project_id] = page
                if update := updates.get(project_id):
                    links = _links(event, update)
                    state = self._pending_blocks(
                        client, project_id, event, links, update.relevance, update.entry(),
                    )
                    pending[project_id] = state.blocks
                current = self._snapshot(client, page, exclude_task_id=owned_task_id, include_tasks=event.phase != "review")
                previous = snapshots[project_id]
                if current.revision == previous.revision:
                    continue
                if update:
                    previously_linked = markdown_references(previous.text)
                    written_refs = state.linked_by_decision - previously_linked
                    written_progress = (
                        update.entry()
                        if update.entry() and state.progress_present and update.entry() not in previous.text
                        else None
                    )
                    partly_applied |= bool(written_refs or written_progress)
                    if self._contains_only_written_blocks(previous, current, event, links, update.relevance,
                                                         written_refs, written_progress):
                        snapshots[project_id] = current
                        continue
                if pending.get(project_id) or (project_id == task_target and not task):
                    changed.append(project_id)
                elif project_id in updates:
                    # A completed append can be followed by a newer review before retry.
                    # Keep the newer card when this write alone cannot explain the changes.
                    superseded.add(project_id)
                    partly_applied = True

            if plan.new_project and not new:
                same_title = self._find_title(client, self.projects_id, plan.new_project.title)
                if same_title or any(_title_key(p.title) == _title_key(plan.new_project.title) for p in context.projects):
                    changed.append("new Project title already exists")
            if changed:
                error = ProjectWriteConflict if partly_applied else ProjectContextChanged
                raise error("Selected Project evidence changed: " + ", ".join(changed))

            if plan.new_project:
                new = self._save_project(client, new, plan.new_project, event, _links(event, plan.new_project), key)
                partly_applied = True

            if plan.task:
                primary = pages[task_target] if task_target else new
                if primary is None:
                    raise ValueError("The Task has no valid primary Project")
                if task_target and not task:
                    self._require_current(client, snapshots[task_target], partly_applied=partly_applied)
                task = self._save_task(client, task, plan.task, primary, key)
                if task and plain_text(task["properties"].get(_KEY, {})) == key:
                    owned_task_id = uuid(task["id"])
                    partly_applied = True

            for project_id, blocks in pending.items():
                if not blocks:
                    continue
                self._require_current(
                    client, snapshots[project_id], partly_applied=partly_applied, exclude_task_id=owned_task_id,
                    include_tasks=event.phase != "review",
                )
                update = updates[project_id]
                self._append_and_verify(client, project_id, event, _links(event, update), update.relevance, update.entry(), blocks)
                partly_applied = True

            if event.phase == "review":
                for project_id, update in updates.items():
                    if project_id not in superseded:
                        self._refresh_card(client, pages[project_id], event, update)
                if plan.new_project:
                    self._refresh_card(client, new, event, plan.new_project)

            project_pages = [
                *(page for project_id, page in pages.items() if project_id in updates or task),
                *([new] if new else []),
            ]
            return ProjectWriteResult(
                project_ids=[uuid(page["id"]) for page in project_pages],
                project_urls=[page["url"] for page in project_pages],
                new_project_id=uuid(new["id"]) if new else None,
                task_id=uuid(task["id"]) if task else None,
                task_url=task["url"] if task else None,
            )

    def _refresh_card(
        self, client: Client, page: dict, event: ProjectEvent, change: ProjectContribution,
    ) -> None:
        """Publish evidence already recorded in the Project without editing other properties."""
        if not change.evidence_ids and event.review_seed.collection != "idea":
            return
        if not card_updates(page["properties"], change):
            return
        project_id = page["id"]
        current = self._retrieve_visible(client, project_id)
        if not current or not _in_collection(current, self.projects_id):
            raise ProjectWriteConflict("Reviewed Project is no longer visible")
        updates = card_updates(current["properties"], change)
        if not updates:
            return
        client.pages.update(page_id=project_id, properties=updates)
        saved = client.pages.retrieve(page_id=project_id)
        if any(plain_text(saved["properties"][name]) != plain_text(value) for name, value in updates.items()):
            raise ProjectWriteConflict("Project Gallery fields failed readback")

    def link_proposal(self, project_ids: list[str], proposal_url: str) -> list[str]:
        """Record a confirmed Workbench proposal in the Projects linked during organization."""
        proposal_id = notion_page_id(proposal_url)
        if not proposal_id:
            raise ValueError("A confirmed Notion proposal URL is required")
        if not project_ids:
            return []
        links = (ArtifactLink(proposal_id, "提案"),)
        confirmed_urls = []
        with Client(auth=self.token) as client:
            if not self._retrieve_visible(client, proposal_id):
                raise ProjectWriteConflict("The Notion proposal is no longer available")
            for project_id in dict.fromkeys(uuid(value) for value in project_ids):
                if not project_id:
                    continue
                page = self._retrieve_visible(client, project_id)
                if not page or not _in_collection(page, self.projects_id):
                    continue
                state = self._pending_blocks(client, project_id, None, links, None, None)
                if state.blocks:
                    self._append_and_verify(client, project_id, None, links, None, None, state.blocks)
                confirmed_urls.append(page["url"])
        return confirmed_urls

    def _require_current(
        self, client: Client, snapshot: ProjectSnapshot, *, partly_applied: bool, exclude_task_id: str | None = None,
        include_tasks: bool = True,
    ) -> None:
        page = self._retrieve_visible(client, snapshot.project_id)
        if page and _in_collection(page, self.projects_id):
            if self._snapshot(client, page, exclude_task_id=exclude_task_id, include_tasks=include_tasks).revision == snapshot.revision:
                return
        error = ProjectWriteConflict if partly_applied else ProjectContextChanged
        raise error(f"Selected Project evidence changed: {snapshot.project_id}")

    @classmethod
    def _contains_only_written_blocks(
        cls, previous: ProjectSnapshot, current: ProjectSnapshot, event: ProjectEvent, links: tuple[ArtifactLink, ...],
        relevance: str, written_refs: set[str], written_progress: str | None,
    ) -> bool:
        """Repair a partial append only when the output is the sole observed change."""
        if not (written_refs or written_progress) or previous.text_truncated or current.text_truncated:
            return False
        if previous.revision.split(":", 1)[0] != current.revision.split(":", 1)[0]:
            return False
        before = durable_markdown(previous.text).strip()
        after = durable_markdown(current.text).strip()
        if before and not after.startswith(before + "\n\n"):
            return False
        remaining = re.split(r"\n\n+", after[len(before):].strip())
        for link in links:
            if link.ref not in written_refs:
                continue
            matching = next((
                block for block in remaining if block.startswith(f"{link.label} · ")
                and block.endswith(f" — {relevance}") and markdown_references(block) == {link.ref}
            ), None)
            if matching is None:
                return False
            remaining.remove(matching)
        if written_progress:
            progress = cls._progress_text(event, written_progress)
            if progress not in remaining:
                return False
            remaining.remove(progress)
        return not remaining

    def _find_key(self, client: Client, data_source_id: str, key: str) -> dict | None:
        response = client.data_sources.query(
            data_source_id=data_source_id, result_type="page", page_size=2,
            filter={"property": _KEY, "rich_text": {"equals": key}},
        )
        rows = response["results"]
        if response["has_more"] or len(rows) > 1:
            raise ProjectWriteConflict("Multiple Notion records share the same Steward Key")
        return self._verify_key(client, data_source_id, rows[0]["id"], key) if rows else None

    def _verify_key(self, client: Client, data_source_id: str, page_id: str, key: str) -> dict:
        page = client.pages.retrieve(page_id=page_id)
        if not _in_collection(page, data_source_id) or plain_text(page["properties"].get(_KEY, {})) != key:
            raise ProjectWriteConflict("Notion Steward Key or destination failed readback")
        return page

    def _find_title(
        self, client: Client, source: str, title: str, *, project_id: str | None = None,
    ) -> list[dict]:
        query = {"property": "Name", "title": {"equals": title}}
        if project_id:
            query = {"and": [_relation_filter(project_id), query]}
        response = client.data_sources.query(data_source_id=source, result_type="page", page_size=100, filter=query)
        return [row for row in response["results"] if _in_collection(row, source)]

    def _save_project(
        self, client: Client, page: dict | None, project: NewProject, event: ProjectEvent,
        links: tuple[ArtifactLink, ...], key: str,
    ) -> dict:
        if page is None:
            children = [link.block(event.title, project.relevance) for link in links]
            if project.entry():
                children.append(paragraph(rich_text(self._progress_text(event, project.entry()))))
            created = client.pages.create(
                parent={"type": "data_source_id", "data_source_id": self.projects_id},
                properties={
                    "Name": {"title": rich_text(project.title)},
                    "Goal": {"rich_text": rich_text(project.goal)},
                    "Type": {"select": {"name": project.type}},
                    "Status": {"select": {"name": project.status}},
                    _KEY: {"rich_text": rich_text(key)},
                },
                children=children,
            )
            page = self._verify_key(client, self.projects_id, created["id"], key)

        state = self._pending_blocks(client, page["id"], event, links, project.relevance, project.entry())
        if state.blocks:
            self._append_and_verify(client, page["id"], event, links, project.relevance, project.entry(), state.blocks)
        return page

    def _save_task(self, client: Client, page: dict | None, task: ProjectTask, primary: dict, key: str) -> dict | None:
        project_id = uuid(primary["id"])
        current = self._retrieve_visible(client, project_id)
        if not current or not _in_collection(current, self.projects_id):
            raise ProjectWriteConflict("The primary Project is unavailable")
        if page:
            if _primary_project_ids(page) != [project_id]:
                raise ProjectWriteConflict("The existing Steward Task has a different primary Project")
            return page

        title_key = _title_key(task.title)
        response = client.data_sources.query(
            data_source_id=self.tasks_id, sorts=_SORT_RECENT, page_size=_TASK_LIMIT + 1,
            result_type="page", filter=_relation_filter(project_id),
        )
        existing = [
            row for row in response["results"] if _in_collection(row, self.tasks_id)
            and _title_key(plain_text(row["properties"]["Name"])) == title_key
        ]
        for match in existing:
            if _primary_project_ids(match) == [project_id]:
                return match
        exact = self._find_title(client, self.tasks_id, task.title, project_id=project_id)
        for match in exact:
            if _primary_project_ids(match) == [project_id]:
                return match
        if existing or exact:
            return None

        properties = {
            "Name": {"title": rich_text(task.title)},
            "Description": {"rich_text": rich_text(task.description)},
            "Project": {"relation": [{"id": project_id}]},
            "Priority": {"select": {"name": task.priority}},
            "Status": {"select": {"name": "Inbox"}},
            _KEY: {"rich_text": rich_text(key)},
        }
        if task.due_date:
            properties[_DUE_DATE] = {"date": {"start": task.due_date.isoformat()}}
        created = client.pages.create(
            parent={"type": "data_source_id", "data_source_id": self.tasks_id}, properties=properties,
        )
        stored = self._verify_key(client, self.tasks_id, created["id"], key)
        if _primary_project_ids(stored) != [project_id]:
            raise ProjectWriteConflict("The Task primary Project failed readback")
        if _stored_date(stored["properties"]) != task.due_date:
            raise ProjectWriteConflict("The Task Due Date failed readback")
        return stored

    @staticmethod
    def _progress_text(event: ProjectEvent, progress: str) -> str:
        if event.phase == "review":
            return f"项目回顾 · {event.title}\n{progress}"
        return f"进展 · {event.title}\n{progress}"

    def _pending_blocks(
        self, client: Client, project_id: str, event: ProjectEvent | None, links: tuple[ArtifactLink, ...],
        relevance: str | None, progress: str | None,
    ) -> _ProjectUpdateState:
        """Check the references and the exact progress independently to preserve linking history."""
        progress_text = self._progress_text(event, progress) if event and progress else None
        wanted = {link.ref for link in links}
        found = set()
        linked_by_decision = set()
        progress_found = progress_text is None
        blocks_left = _BLOCK_LIMIT
        cursors = deque([(project_id, None)])
        while cursors and (wanted - found or not progress_found):
            parent, cursor = cursors.popleft()
            response = client.blocks.children.list(block_id=parent, start_cursor=cursor, page_size=100)
            if response["has_more"]:
                cursors.appendleft((parent, response["next_cursor"]))
            blocks_left -= len(response["results"])
            if blocks_left < 0:
                raise ProjectWriteConflict("Project block scan exceeded its limit while verifying links or progress")
            for block in response["results"]:
                if block.get("archived") or block.get("in_trash"):
                    continue
                matched = block_references(block) & wanted
                found.update(matched)
                kind = block["type"]
                if kind == "paragraph":
                    text = plain_text(block[kind])
                    if text == progress_text:
                        progress_found = True
                    if relevance and matched and text.endswith(f" — {relevance}"):
                        linked_by_decision.update(link.ref for link in links if link.ref in matched and text.startswith(f"{link.label} · "))
                if block["has_children"] and kind not in {"child_page", "child_database", "link_to_page"}:
                    cursors.append((block["id"], None))
        missing = [link.block(event.title if event else "", relevance) for link in links if link.ref not in found]
        if not progress_found:
            missing.append(paragraph(rich_text(progress_text)))
        return _ProjectUpdateState(missing, linked_by_decision, progress_found)

    def _append_and_verify(
        self, client: Client, project_id: str, event: ProjectEvent | None, links: tuple[ArtifactLink, ...],
        relevance: str | None, progress: str | None, blocks: list[dict],
    ) -> None:
        client.blocks.children.append(block_id=project_id, children=blocks)
        if self._pending_blocks(client, project_id, event, links, relevance, progress).blocks:
            raise ProjectWriteConflict("Project links or progress failed Notion readback")
