"""Maintain proposal reports, human reviews, and results in Notion Workbench."""

from collections.abc import Mapping
import hashlib
import re

from plugins._shared.notion.client import Client
from plugins._shared.notion.illustrations import PLACEHOLDER

from assistant.components.coordination.curator.models import CurationDecision, RetainedArtifact
from assistant.components.coordination.router.actions import supports_external_report
from assistant.components.data.sources.models import SourceMaterial
from assistant.components.coordination.proposer.models import Proposal
from assistant.components.coordination.proposer.review import RESERVED_REVIEW_TEXT, approval_scope, fallback_review
from assistant.components.execution.task_worker.models import TaskResult
from assistant.components.data.workbench.models import SUBMIT_EXTERNAL_RESULT, WorkbenchItem, result_publication_key
from assistant.components.data.workbench.protocol import ExternalReportError, WorkbenchProtocol
from logger import get_logger, trace_call
from plugins._shared.notion.config import NotionSettings
from plugins._shared.notion.schema import ensure_number, ensure_rich_text, ensure_select_option


EXTERNAL_REPORT_HEADING = "## External report"
INPUT_GUIDE = "请在 Human Instruction 中答复，Human Review 选 Revision Requested 或 Approved。"


class IncompleteWorkbenchMarkdown(ValueError):
    """Notion could export only part of the requested page body."""


def assignment_text(text: str) -> str:
    """Keep the complete assignment inline without creating editable report boundaries."""
    inline = " ".join(text.split())
    return RESERVED_REVIEW_TEXT.sub(
        lambda match: match[0].removeprefix("## ") if match[0].startswith("## ") else "", inline,
    ).strip()


def publication_key(kind: str, value: str) -> str:
    """Identify report content for recovering writes with lost acknowledgements.

    Args:
        kind: Proposal, result, or clarification report role.
        value: Canonical content of that report.

    Returns:
        Stable human-visible publication marker.
    """
    key = f"{kind}:{hashlib.sha256(value.encode()).hexdigest()}"
    return key


class Workbench(WorkbenchProtocol):
    """Own Notion connections and expose proposal-oriented storage operations."""

    def __init__(self, options: Mapping[str, object]):
        """Read configuration without making a Notion request.

        Args:
            options: Notion connection and data source settings.
        """
        self.settings = NotionSettings.model_validate(options)
        self.logger = get_logger("plugins.data.workbench.notion")

    @trace_call("component", "workbench.list_items")
    def list_items(self, statuses: list[str]) -> list[WorkbenchItem]:
        """Read current proposals and reviews directly from page properties.

        Args:
            statuses: Lifecycle states included in the Notion query.

        Returns:
            Matching pages and their proposal and review content.
        """
        page_filter = {
            "or": [
                {"property": "Status", "select": {"equals": status}}
                for status in statuses
            ],
        }

        with Client(auth=self.settings.token) as client:
            pages = self._query_pages(
                client, self.settings.workbench_data_source_id, page_filter,
            )
            items = [self._parse_item(page) for page in pages]
        self.logger.info("kind=script provider=notion Workbench status query completed: statuses=%s pages=%d.", statuses, len(items))
        return items

    @trace_call("component", "workbench.read_item")
    def read_item(self, page_id: str) -> WorkbenchItem:
        """Read a proposal immediately before acting on its review.

        Args:
            page_id: Workbench page ID.

        Returns:
            Current proposal page and human review values.
        """
        self.logger.debug(
            'kind=script provider=notion Reading Workbench properties.',
            extra={"details": {'page': page_id}},
        )
        with Client(auth=self.settings.token) as client:
            page = client.pages.retrieve(page_id=page_id)
            item = self._parse_item(page)
            # A property-only error/status update must not invalidate reviewed
            # document content. The workflow separately verifies human fields.
            from assistant.runtime.records import digest
            item.document_fingerprint = digest(self._markdown(client, page_id))
        self.logger.debug(
            'kind=script provider=notion Workbench properties read: status=%s confirmed=%s.',
            item.status,
            item.publication_applied,
            extra={"details": {'page': page_id}},
        )
        return item

    @trace_call("component", "workbench.read_external_report")
    def read_external_report(self, page_id: str) -> str:
        """Read the final user-authored section, preserving Markdown and source links."""
        self.logger.debug("Reading submitted external report.", extra={"details": {"page": page_id}})
        with Client(auth=self.settings.token) as client:
            try:
                body = self._markdown(client, page_id)
            except IncompleteWorkbenchMarkdown as error:
                raise ExternalReportError("Notion returned an incomplete report. Add the report text and "
                                          "stable evidence links in Workbench, then submit it again.") from error
        lines = body.splitlines(keepends=True)
        start = None
        fence = ""
        for index, line in enumerate(lines):
            code = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if fence:
                if code and code[1].startswith(fence) and not code[2].strip():
                    fence = ""
            elif code:
                fence = code[1]
            elif line.rstrip() == EXTERNAL_REPORT_HEADING:
                if start is not None:
                    raise ExternalReportError("Keep one 'External report' heading and place the report beneath it.")
                start = index + 1
        report = "".join(lines[start:]).strip() if start is not None else ""
        if not report.replace("<empty-block/>", "").strip():
            report = ""
        self.logger.debug("External report read: characters=%d.", len(report),
                          extra={"details": {"page": page_id}})
        return report

    @staticmethod
    def _destination(artifact: RetainedArtifact) -> str:
        if getattr(artifact, "target_idea_page_id", None):
            target = artifact.target_idea_page_id.replace("-", "")
            return f"[追加到指定 Idea](https://www.notion.so/{target})"
        return "Create an adopted Idea" if artifact.kind == "idea" else "Save a Spark"

    def read_retention_text(self, page_id: str, artifact: RetainedArtifact) -> str:
        """Read the approved, editable material from its section in the Workbench report."""
        with Client(auth=self.settings.token) as client:
            body = self._markdown(client, page_id)
        before, sep, material = body.partition("## Material to retain")
        accepted = [self._destination(artifact)]
        if artifact.target_idea_page_id:
            accepted.append(f"Append finding to Idea {artifact.target_idea_page_id}")
        if not sep or not any(f"Destination: {name}" in before.splitlines() for name in accepted):
            raise ValueError("The retention destination or section changed. Request a revision to change the destination.")
        material = re.sub(r"\n+Workflow: [^\n]+\s*$", "", material).strip()
        if not material:
            raise ValueError("The approved material is empty. Add content in Workbench before retaining it.")
        return material

    @trace_call("component", "workbench.submit")
    def submit(self, source: SourceMaterial, proposal: Proposal, workflow_id: str = "") -> WorkbenchItem:
        """Create a proposal report awaiting human review.

        Args:
            source: Original input associated with the proposal.
            proposal: Current agent-generated proposal.
            workflow_id: Stable property used for write recovery.

        Returns:
            Created Workbench page with its report and review properties.
        """
        self.logger.info(
            'kind=script provider=notion Submitting Workbench proposal: title=%r source=%s version=%d proposal_kind=%s.',
            proposal.title,
            source.kind,
            proposal.version,
            proposal.kind,
            extra={"details": {'page': source.page_id, 'workflow': workflow_id}},
        )
        properties = {
            "Name": {"title": self._rich_text(getattr(proposal, "review_title", "") or proposal.title)},
            "Status": {"select": {"name": {"resolution": "Needs Resolution", "clarification": "Needs Input"}.get(proposal.kind, "Open")}},
            "Source": {"rich_text": self._rich_text(source.url)},
            "Source Kind": {"rich_text": self._rich_text(source.kind)},
            "Execution Error": {"rich_text": []},
            "Human Review": {"select": {"name": "Pending"}},
            "Result Review": {"select": {"name": "Pending"}},
            "Proposal Version": {"number": proposal.version},
            "Source Version": {"number": source.version},
            "Selected Action": {"rich_text": self._rich_text(proposal.selected_action.id if proposal.selected_action else "")},
        }
        report = self._report_text(source, proposal)
        key = publication_key("proposal", proposal.scope_json())
        if workflow_id:
            properties["Workflow ID"] = {"rich_text": self._rich_text(workflow_id)}
        if proposal.kind == "execution" and proposal.selected_action and supports_external_report(proposal.selected_action.id):
            report += (f"\n\n若已自行完成，请在下方粘贴报告及依据链接，Human Review 选 {SUBMIT_EXTERNAL_RESULT}。"
                       f"\n\n{EXTERNAL_REPORT_HEADING}")

        with Client(auth=self.settings.token) as client:
            existing = []
            if workflow_id:
                existing = self._query_pages(
                    client, self.settings.workbench_data_source_id,
                    {"property": "Workflow ID", "rich_text": {"equals": workflow_id}},
                )
                if len(existing) > 1:
                    raise ValueError(f"Duplicate Workbench workflow: {workflow_id}")
            if existing:
                page = existing[0]
                self.logger.info(
                    'kind=script provider=notion Recovering existing Workbench proposal; checking confirmation.',
                    extra={"details": {'page': page['id']}},
                )
            else:
                self.logger.info(
                    'kind=script provider=notion Creating Workbench proposal: title=%r.',
                    proposal.title,
                    extra={"details": {'source_page': source.page_id}},
                )
                page = client.pages.create(
                    parent={"type": "data_source_id", "data_source_id": self.settings.workbench_data_source_id},
                    properties=properties,
                    markdown=report,
                )
            page_id = page["id"]
            stored_key = self._plain_text(page["properties"].get("Publication Key", {}).get("rich_text", []))
            if stored_key != key:
                # A previous attempt may have created the page but failed before
                # confirming it. Reuse that page rather than creating another.
                if existing and stored_key:
                    raise ValueError("Workbench already holds a different publication for this workflow")
                # Creation already supplied the complete Markdown. Reconfirming its
                # receipt must preserve edits made before the lost acknowledgement.
                self._confirm_publication(client, page_id, key, {
                    "Proposal Version": {"number": proposal.version},
                    "Source Kind": {"rich_text": self._rich_text(source.kind)},
                    "Selected Action": properties["Selected Action"],
                    "Execution Error": {"rich_text": []},
                })
            else:
                self.logger.info(
                    'kind=checkpoint Workbench proposal already confirmed; preserving human review.',
                    extra={"details": {'page': page_id}},
                )
        item = self.read_item(page_id)
        item.proposal = proposal
        item.source_kind = source.kind
        self.logger.info(
            'kind=script provider=notion Workbench proposal verified: title=%r status=%s.',
            item.title,
            item.status,
            extra={"details": {'page': item.page_id, 'url': item.url}},
        )
        return item

    @trace_call("component", "workbench.set_status")
    def set_status(self, item: WorkbenchItem, status: str) -> None:
        """Update a proposal lifecycle status while retaining human feedback.

        Args:
            item: Workbench page to update.
            status: Lifecycle value such as Deprecated or Archived.
        """
        self.logger.info(
            'kind=script provider=notion Updating Workbench status: title=%r from=%s to=%s.',
            item.title,
            item.status,
            status,
            extra={"details": {'page': item.page_id}},
        )
        with Client(auth=self.settings.token) as client:
            client.pages.update(
                page_id=item.page_id,
                properties={"Status": {"select": {"name": status}}},
            )
            page = client.pages.retrieve(page_id=item.page_id)
            if self._select(page["properties"], "Status") != status:
                raise ValueError(f"Workbench status readback failed: {item.page_id}")
        self.logger.info(
            'kind=script provider=notion Workbench status verified: title=%r status=%s.',
            item.title,
            status,
            extra={"details": {'page': item.page_id}},
        )

    @trace_call("component", "workbench.save_result")
    def save_result(self, item: WorkbenchItem, result: TaskResult) -> None:
        """Write the deliverable before confirming its Executed state.

        Args:
            item: Proposal snapshot defining the approved scope.
            result: Completed deliverable, excluding execution telemetry.
        """
        self.logger.info(
            'kind=script provider=notion Saving execution result: title=%r characters=%d action=%s.',
            item.title,
            len(result.content),
            result.action_id,
            extra={"details": {'page': item.page_id}},
        )
        if item.proposal is None:
            raise ValueError("Cannot save execution results for an unmanaged proposal")
        key = result_publication_key(item.proposal.version, result.model_dump_json(exclude={"process", "action_id"}))
        current = self.read_item(item.page_id)
        executed = {
            "Status": {"select": {"name": "Executed"}},
            "Result Review": {"select": {"name": "Pending"}},
            "Execution Error": {"rich_text": []},
        }
        external = getattr(result, "delivery_source", "executor") == "external"
        if current.publication_key == key:
            if external and current.status == "Executed":
                return
            if current.status == "Open" or (current.status == "Executed" and current.result_review == "Unqualified" and item.result_review == "Unqualified"):
                with Client(auth=self.settings.token) as client:
                    self._confirm_publication(client, item.page_id, key, executed)
                self.logger.info('Existing result advanced to Executed: title=%r.', item.title)
                return
            if current.execution_error:
                self.save_error(current, "")
            self.logger.info(
                'kind=checkpoint Execution result already confirmed: status=%s; human acceptance preserved.',
                current.status,
                extra={"details": {'page': item.page_id}},
            )
            return

        if external:
            if (current.status != "Open" or current.human_review != SUBMIT_EXTERNAL_RESULT
                    or current.publication_key != item.publication_key
                    or current.proposal_version != item.proposal_version
                    or current.selected_action_id != item.selected_action_id):
                raise RuntimeError("The Workbench decision changed before the external report could be received.")
            # The author already published the report and its attachments. Confirm
            # the saved version in place while preserving the native Notion blocks.
            with Client(auth=self.settings.token) as client:
                self._confirm_publication(client, item.page_id, key, executed)
            self.logger.info("External report received: title=%r status=Executed acceptance=Pending.", item.title)
            return

        heading = "Plan for review" if result.plan is not None else "Execution result"
        body = result.plan.markdown() if result.plan is not None else result.content
        content = f"## {heading}\n\n" + body
        if result.plan is not None:
            content += ("\n\nSet Result Review to Qualified to confirm this plan. "
                        "The assistant will prepare a new execution proposal with the confirmed plan; "
                        "that proposal requires fresh approval before execution.")
        for artifact in result.artifacts:
            if artifact.content != body:
                content += f"\n\n## Proposed {artifact.kind}: {artifact.title}\n\n{artifact.content}"
            content += f"\n\nRetention reason: {artifact.reason}"
            if getattr(artifact, "target_idea_page_id", None):
                content += f"\n\nDestination: {self._destination(artifact)}"
            if artifact.reading:
                content += "\n\nReading properties:\n\n" + artifact.reading.model_dump_json(indent=2)
        # Keep review text independent of expiring file URLs.
        manuscript = getattr(result, "manuscript", None)
        figures = [figure for article in [manuscript, *result.artifacts]
                   for figure in getattr(article, "illustrations", [])]
        if figures:
            purposes = {plan.id: plan.purpose for plan in getattr(manuscript, "illustration_requests", [])}
            captions = {}
            for figure in figures:
                label = "静态图" if getattr(figure, "format", "interactive") == "static" else "交互图"
                captions[figure.id] = f"（{label}将在归档后显示）{purposes.get(figure.id, '')}"
            content = PLACEHOLDER.sub(lambda m: captions.get(m[1], "（插图将在归档后显示）"), content)
        with Client(auth=self.settings.token) as client:
            self._prepend(client, item.page_id, content)
            # The code and lifecycle state are one property update, after the
            # body call succeeds. A retry must not reset subsequent human review.
            self._confirm_publication(client, item.page_id, key, executed)
        self.logger.info(
            'kind=script provider=notion Execution result confirmed: title=%r status=Executed acceptance=Pending.',
            item.title,
            extra={"details": {'page': item.page_id}},
        )

    @trace_call("component", "workbench.request_input")
    def request_input(self, item: WorkbenchItem, question: str) -> None:
        """Publish a clarification proposal waiting for a human answer.

        Args:
            item: Managed proposal requiring additional user input.
            question: Focused clarification requested by the router.
        """
        self.logger.info(
            'kind=script provider=notion Publishing clarification: title=%r question=%r.',
            item.title, question,
            extra={"details": {'page': item.page_id}},
        )
        if item.proposal is None:
            raise ValueError("Cannot request execution input for an unmanaged proposal")
        key = publication_key("clarification", question)
        current = self.read_item(item.page_id)
        if current.publication_key == key:
            self.logger.info(
                'kind=checkpoint Clarification already confirmed; human review preserved.',
                extra={"details": {'page': item.page_id}},
            )
            return

        content = f"## 请补充信息\n\n{question}\n\n{INPUT_GUIDE}"
        with Client(auth=self.settings.token) as client:
            self._prepend(client, item.page_id, content)
            self._confirm_publication(client, item.page_id, key, {
                "Status": {"select": {"name": "Needs Input"}},
                "Human Review": {"select": {"name": "Pending"}},
                "Execution Error": {"rich_text": []},
            })
        self.logger.info(
            'kind=script provider=notion Clarification confirmed: title=%r status=Needs Input; awaiting an answer in Human Instruction.',
            item.title,
            extra={"details": {'page': item.page_id}},
        )

    @trace_call("component", "workbench.save_error")
    def save_error(self, item: WorkbenchItem, error: str) -> None:
        """Retain the latest error without changing human feedback or approval.

        Args:
            item: Proposal whose execution failed.
            error: Actual exception description for manual diagnosis or retry.
        """
        self.logger.info("kind=script provider=notion Publishing execution error.",
                         extra={"details": {"page": item.page_id}})
        # Keep a short human-facing diagnosis; DBOS and logs retain full details.
        summary = error[:4000]
        with Client(auth=self.settings.token) as client:
            client.pages.update(page_id=item.page_id, properties={
                "Execution Error": {"rich_text": self._rich_text(summary)},
            })
            page = client.pages.retrieve(page_id=item.page_id)
            stored = self._plain_text(page["properties"]["Execution Error"]["rich_text"])
            if stored != summary:
                raise ValueError(f"Execution error readback failed: {item.page_id}")
        self.logger.info("kind=script provider=notion Execution error published; review state unchanged.",
                         extra={"details": {"page": item.page_id}})

    @trace_call("component", "workbench.save_curation")
    def save_curation(self, item: WorkbenchItem, decision: CurationDecision) -> None:
        """Replace the current extraction checkpoint and verify its readback.

        Args:
            item: Human-accepted task being finalized.
            decision: Latest extraction decision and verified destination links.
        """
        # DBOS owns extraction checkpoints; retained outcomes use ArtifactPublisher.
        item.curation = decision

    def _query_pages(self, client: Client, data_source_id: str, page_filter: dict | None = None, limit: int | None = None) -> list[dict]:
        """Read every page in a data source with an optional property filter.

        Args:
            client: Client owned by the current operation.
            data_source_id: Data source to query.
            page_filter: Notion filter for eligible source pages.
            limit: Optional maximum number of eligible pages to retrieve.

        Returns:
            Page objects from all query result pages.
        """
        pages = []
        cursor = None
        query_number = 0
        self.logger.debug(
            'kind=script provider=notion Querying Notion collection: limit=%s.',
            limit or 'all matching',
            extra={"details": {'data_source': data_source_id}},
        )
        self.logger.debug("kind=script provider=notion Notion collection filter.",
                          extra={"details": {"filter": page_filter}})
        while True:
            arguments = {"data_source_id": data_source_id, "page_size": 100, "result_type": "page"}
            if limit is not None:
                arguments["page_size"] = min(100, limit - len(pages))
                arguments["sorts"] = [{"timestamp": "created_time", "direction": "ascending"}]
            if page_filter is not None:
                arguments["filter"] = page_filter
            if cursor is not None:
                arguments["start_cursor"] = cursor

            response = client.data_sources.query(**arguments)
            query_number += 1
            pages.extend(response["results"])
            self.logger.debug("kind=script provider=notion Notion query batch %d: returned=%d total=%d has_more=%s.",
                             query_number, len(response["results"]), len(pages), response["has_more"])
            if not response["has_more"] or limit is not None and len(pages) >= limit:
                break
            cursor = response["next_cursor"]

        return pages

    def _parse_item(self, page: dict) -> WorkbenchItem:
        """Convert a Workbench page into workflow-facing data.

        Args:
            page: Notion page containing current review properties.

        Returns:
            Current structured proposal and human decisions, without a body fetch.
        """
        properties = page["properties"]
        proposal = None
        item = WorkbenchItem(
            page_id=page["id"],
            url=page["url"],
            title=self._title(page),
            revision=page.get("last_edited_time", ""),
            status=self._select(properties, "Status"),
            human_review=self._select(properties, "Human Review"),
            human_instruction=self._plain_text(properties.get("Human Instruction", {}).get("rich_text", [])),
            result_review=self._select(properties, "Result Review"),
            result_feedback=self._plain_text(properties.get("Result Feedback", {}).get("rich_text", [])),
            source_url=self._source_url(properties),
            source_kind=self._plain_text(properties.get("Source Kind", {}).get("rich_text", [])) or None,
            proposal=proposal,
            result=None,
            curation=None,
            publication_key=self._plain_text(properties.get("Publication Key", {}).get("rich_text", [])),
            publication_applied=bool(properties.get("Publication Key", {}).get("rich_text", [])),
            proposal_version=properties.get("Proposal Version", {}).get("number"),
            execution_error=self._plain_text(properties.get("Execution Error", {}).get("rich_text", [])),
            selected_action_id=self._plain_text(properties.get("Selected Action", {}).get("rich_text", [])),
        )
        return item

    def _markdown(self, client: Client, page_id: str) -> str:
        """Read a complete page body rather than a truncated source snapshot.

        Args:
            client: Client owned by the current operation.
            page_id: Notion page to read.

        Returns:
            Markdown body of the page.
        """
        content = client.pages.retrieve_markdown(page_id=page_id)
        if content["truncated"] or content["unknown_block_ids"]:
            raise IncompleteWorkbenchMarkdown(f"Notion page {page_id} has incomplete Markdown content")
        body = content["markdown"].strip()
        return body

    def _prepend(self, client: Client, page_id: str, content: str) -> None:
        """Keep human notes, attachments and the final editable report intact on retry."""
        if self._markdown(client, page_id).startswith(content.strip()):
            return
        client.pages.update_markdown(
            page_id=page_id, type="insert_content",
            insert_content={"content": content + "\n\n", "position": {"type": "start"}},
        )

    def _report_text(self, source: SourceMaterial, proposal: Proposal) -> str:
        """Render only the current human-readable proposal as Markdown.

        Args:
            source: Original source used for this proposal version.
            proposal: Current proposal to display.

        Returns:
            Report without machine metadata, model traces, or prior versions.
        """
        body = getattr(proposal, "review_text", "") or fallback_review(source, proposal)[1]
        scope = getattr(proposal, "review_scope", "") or approval_scope(proposal)
        lines = [body]
        details = []
        if proposal.kind == "execution":
            lines.append(f"**本次批准范围**　{scope}")
            planning = proposal.selected_action and proposal.selected_action.id == "plan"
            action = assignment_text(proposal.action)
            result = assignment_text(proposal.expected_result)
            task_label, result_label = ("待规划的工作", "规划目标") if planning else ("具体委托", "预期交付")
            if action == result:
                lines.append(f"**{task_label}与{result_label}**　{action}")
            else:
                lines.extend([f"**{task_label}**　{action}", f"**{result_label}**　{result}"])
            if proposal.execution_plan:
                details.append(proposal.execution_plan.markdown())
            else:
                if planning:
                    details.append("后续工作设想，具体方案待制定")
                steps = dict.fromkeys(assignment_text(step) for step in proposal.plan)
                for shown in ("", action, result):
                    steps.pop(shown, None)
                details.extend(f"{i}. {step}" for i, step in enumerate(steps, 1))
        elif proposal.kind == "clarification":
            lines.append(scope + INPUT_GUIDE)
            if getattr(proposal, "review_text", ""):
                details.extend(q for q in proposal.questions if q not in body)
        elif proposal.kind == "resolution":
            if getattr(proposal, "review_evidence", ""):
                details.append(proposal.review_evidence)
            lines.append(f"**Resolve**　{scope}可先在 Human Instruction 写明意见。"
                         "选 Rejected 将停止本次处理，已保存的内容仍可查阅。")
        elif proposal.kind == "retention":
            lines.append(scope + "可直接编辑下方材料或补充 Human Instruction，确认后将 Human Review 设为 Approved。")

        links = {source.url: "原始材料"}
        for archive in [source.archive, *source.additional_archives]:
            if archive:
                links.setdefault(archive.url, "已归档阅读")
        for url in getattr(proposal, "review_references", []):
            links.setdefault(url, "相关工作")
        if source.kind == "brainstorm":
            for url in source.metadata.get("evidence", []):
                links.setdefault(url, "研究依据")
        details.extend(f"[{label}]({url})" for url, label in links.items() if url)
        if details:
            nested = "\n".join("\t" + line for part in details for line in part.splitlines())
            label = "核对依据与原记录" if proposal.kind == "resolution" else "安排与参考材料"
            lines.append(f"<details>\n<summary>{label}</summary>\n{nested}\n</details>")
        if proposal.kind == "retention":
            artifact = proposal.retention
            lines.extend([f"Destination: {self._destination(artifact)}", f"留存标题　{artifact.title}",
                          "## Material to retain", artifact.content])
        elif proposal.kind == "execution":
            lines.append("Human Review 选 Approved 即授权本次工作。请在 Human Instruction 写明补充要求，"
                         "如需调整范围请选 Revision Requested。")
        return "\n\n".join(lines)

    @trace_call("component", "workbench.initialize_schema")
    def initialize_schema(self) -> None:
        """Initialize lifecycle, visible proposal version, and publication receipt."""
        with Client(auth=self.settings.token) as client:
            ensure_select_option(client, self.settings.workbench_data_source_id, "Human Review", SUBMIT_EXTERNAL_RESULT)
            ensure_select_option(client, self.settings.workbench_data_source_id, "Status", "Finished")
            ensure_select_option(client, self.settings.workbench_data_source_id, "Status", "Superseded")
            ensure_select_option(client, self.settings.workbench_data_source_id, "Status", "Needs Input")
            ensure_select_option(client, self.settings.workbench_data_source_id, "Status", "Needs Resolution")
            ensure_select_option(client, self.settings.workbench_data_source_id, "Human Review", "Resolve")
            ensure_rich_text(client, self.settings.workbench_data_source_id, "Publication Key")
            ensure_rich_text(client, self.settings.workbench_data_source_id, "Workflow ID")
            ensure_number(client, self.settings.workbench_data_source_id, "Proposal Version")
            ensure_number(client, self.settings.workbench_data_source_id, "Source Version")
            ensure_rich_text(client, self.settings.workbench_data_source_id, "Source Kind")
            ensure_rich_text(client, self.settings.workbench_data_source_id, "Execution Error")
            ensure_rich_text(client, self.settings.workbench_data_source_id, "Selected Action")

    def _confirm_publication(
        self, client: Client, page_id: str, key: str, properties: dict | None = None,
    ) -> None:
        """Write a publication receipt after body success and read back only it.

        Args:
            client: Connection owned by the publication operation.
            page_id: Workbench page whose body write succeeded.
            key: Deterministic receipt for this report.
            properties: Lifecycle fields applied together with the receipt.
        """
        self.logger.info(
            'kind=script provider=notion Confirming Workbench publication.',
            extra={"details": {'page': page_id}},
        )
        updates = dict(properties or {})
        updates["Publication Key"] = {"rich_text": self._rich_text(key)}
        try:
            client.pages.update(page_id=page_id, properties=updates)
            page = client.pages.retrieve(page_id=page_id)
            stored = self._plain_text(page["properties"]["Publication Key"]["rich_text"])
            if stored != key:
                raise ValueError(f"Workbench publication key readback failed: {page_id}")
        except Exception:
            self.logger.exception(
                'kind=script provider=notion Workbench publication confirmation failed.',
                extra={"details": {'page': page_id}},
            )
            raise
        self.logger.info(
            'kind=script provider=notion Workbench publication confirmed.',
            extra={"details": {'page': page_id}},
        )

    def _rich_text(self, text: str) -> list[dict]:
        """Split text into the SDK's rich-text fragments.

        Args:
            text: Text to write without changing its content.

        Returns:
            Text fragments each within Notion's content length limit.
        """
        fragments = [
            {"type": "text", "text": {"content": text[offset:offset + 2000]}}
            for offset in range(0, len(text), 2000)
        ]
        return fragments

    def _plain_text(self, fragments: list[dict]) -> str:
        """Join text fragments returned by Notion.

        Args:
            fragments: Rich-text values read from a page property.

        Returns:
            Combined plain text.
        """
        text = "".join(fragment["plain_text"] for fragment in fragments)
        return text

    def _title(self, page: dict) -> str:
        """Read a page title independently of the title property's name.

        Args:
            page: Notion page including properties.

        Returns:
            Combined page title.
        """
        title_property = next(value for value in page["properties"].values() if value["type"] == "title")
        title = self._plain_text(title_property["title"])
        return title

    def _select(self, properties: dict, name: str) -> str:
        """Read an optional select value from legacy or current records.

        Args:
            properties: Notion page properties.
            name: Select property name.

        Returns:
            Selected option name, or an empty string when unset.
        """
        option = properties.get(name, {}).get("select")
        name = option["name"] if option else ""
        return name

    def _source_url(self, properties: dict) -> str:
        """Read the first original source link without dropping legacy mentions.

        Args:
            properties: Notion page properties including Source rich text.

        Returns:
            Source URL found in text, hyperlinks, or page mentions.
        """
        source_property = properties.get("Source", {})
        if source_property.get("url"):
            return source_property["url"]

        for fragment in source_property.get("rich_text", []):
            if fragment.get("href"):
                return fragment["href"]
            mention = fragment.get("mention", {})
            if mention.get("type") == "page":
                page_id = mention["page"]["id"].replace("-", "")
                return f"https://www.notion.so/{page_id}"
            match = re.search(r"https?://[^\s<>]+", fragment.get("plain_text", ""))
            if match:
                return match.group(0)

        return ""
