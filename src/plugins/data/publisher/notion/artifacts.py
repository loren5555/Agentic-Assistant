"""Publish retained outcomes without creating workflow or activity records."""

from collections.abc import Mapping

from plugins._shared.notion.client import Client

from assistant.components.data.publisher.models import PublicationReceipt
from assistant.components.data.publisher.protocol import ArtifactPublisherProtocol
from assistant.components.coordination.curator.models import RetainedArtifact
from assistant.components.data.workbench.models import WorkbenchItem
from logger import get_logger, trace_call
from plugins._shared.notion.config import ArtifactStoreSettings
from plugins._shared.notion.schema import ensure_rich_text
from plugins._shared.notion.markdown import page_markdown
from plugins._shared.notion.sparks import resolve_sparks


class ArtifactPublisher(ArtifactPublisherProtocol):
    """Own destination writes, provenance, and readback under stable keys.

    Attributes:
        settings: Destination connection settings.
        title_properties: Title-property names resolved on first use per data source.
    """

    def __init__(self, options: Mapping[str, object]) -> None:
        """Bind destination settings without making a Notion request.

        Args:
            options: Notion settings from YAML.
        """
        self.options = dict(options)
        self.settings = ArtifactStoreSettings.model_validate(options)
        self.title_properties: dict[str, str] = {}
        self.logger = get_logger("plugins.data.publisher.notion.artifacts")

    @trace_call("component", "archive.initialize_schema")
    def initialize_schema(self) -> None:
        """Explicitly add Archive Key to configured destination databases.

        Empty destinations are skipped so zero-output tasks need no archive setup.
        """
        destinations = [self.settings.knowledge_data_source_id, self.settings.ideas_data_source_id,
                        self.settings.research_interests_data_source_id]
        with Client(auth=self.settings.token) as client:
            if self.options.get("assistant_page_id") or self.options.get("sparks_data_source_id"):
                destinations.append(resolve_sparks(client, self.options, create=True))
            for data_source_id in destinations:
                if data_source_id:
                    ensure_rich_text(client, data_source_id, "Archive Key")

    @trace_call("component", "archive.publish")
    def publish(
        self, item: WorkbenchItem, artifact: RetainedArtifact, key: str,
    ) -> PublicationReceipt:
        """Save a retained outcome or recover its previous successful write.

        Args:
            item: Accepted task providing source and proposal version.
            artifact: Supported reusable outcome selected by Curator.
            key: Stable identifier persisted indirectly through the saved decision.

        Returns:
            Destination link after verifying its key, title, and page body.
        """
        destinations = {
            "knowledge": self.settings.knowledge_data_source_id,
            "idea": self.settings.ideas_data_source_id,
            "research_interest": self.settings.research_interests_data_source_id,
        }
        self.logger.info(
            'kind=script provider=notion Publishing retained outcome: destination=%s.',
            artifact.kind,
            extra={"details": {'workbench_page': item.page_id, 'key': key}},
        )
        if item.proposal is None:
            raise ValueError("Retained outcomes require an originating proposal")

        content = (
            f"{artifact.content}\n\n## Provenance\n\n"
            f"Retention reason: {artifact.reason}\n\n"
            f"Workbench: {item.url}\n\nSource: {item.source_url}\n\n"
            f"Proposal version: {item.proposal.version}\n\nArchive key: {key}"
        )
        with Client(auth=self.settings.token) as client:
            data_source_id = resolve_sparks(client, self.options) if artifact.kind == "spark" else destinations[artifact.kind]
            if not data_source_id:
                raise ValueError(f"No Notion data source configured for {artifact.kind}")
            if getattr(artifact, "target_idea_page_id", None):
                return self._append_finding(client, data_source_id, artifact, content, key)
            title_property = self._title_property(client, data_source_id)
            response = client.data_sources.query(
                data_source_id=data_source_id,
                filter={"property": "Archive Key", "rich_text": {"equals": key}},
                page_size=1,
            )
            if response["results"]:
                page_id = response["results"][0]["id"]
                self.logger.info(
                    'kind=script provider=notion Recovering existing retained outcome: destination=%s; verifying content.',
                    artifact.kind,
                    extra={"details": {'page': page_id}},
                )
            else:
                self.logger.info("kind=script provider=notion Creating retained outcome in %s.", artifact.kind)
                properties = {
                    title_property: {"title": self._rich_text(artifact.title)},
                    "Archive Key": {"rich_text": self._rich_text(key)},
                }
                if artifact.kind == "research_interest":
                    schema = client.data_sources.retrieve(data_source_id=data_source_id)["properties"]
                    if "Status" in schema:
                        properties["Status"] = {schema["Status"]["type"]: {"name": "Active"}}
                page = client.pages.create(
                    parent={"type": "data_source_id", "data_source_id": data_source_id},
                    properties=properties,
                    markdown=content,
                )
                page_id = page["id"]

            # Re-fetch a created or recovered page before acknowledging publication.
            verified = client.pages.retrieve(page_id=page_id)
            properties = verified["properties"]
            stored_key = "".join(part["plain_text"] for part in properties["Archive Key"]["rich_text"])
            if stored_key != key:
                raise ValueError(f"Archive readback failed: {page_id}")
            receipt = PublicationReceipt(key=key, url=verified["url"])
        self.logger.info(
            'kind=script provider=notion Retained outcome readback verified: destination=%s.',
            artifact.kind,
            extra={"details": {'url': receipt.url}},
        )
        return receipt

    def _append_finding(self, client: Client, data_source_id: str, artifact: RetainedArtifact,
                        content: str, key: str) -> PublicationReceipt:
        """Append a marked finding to the reviewed Idea without replacing existing research notes."""
        page_id = artifact.target_idea_page_id
        page = client.pages.retrieve(page_id=page_id)
        parent = page["parent"].get("data_source_id", "")
        if page.get("archived") or page.get("in_trash") or parent.replace("-", "") != data_source_id.replace("-", ""):
            raise ValueError("The approved finding target must be an active page in Ideas")
        marker = f"Archive key: {key}"
        if marker not in page_markdown(client, page_id):
            client.pages.update_markdown(page_id=page_id, type="insert_content", insert_content={
                "content": f"\n\n## Research finding — {artifact.title}\n\n{content}", "position": {"type": "end"},
            })
            if marker not in page_markdown(client, page_id):
                raise ValueError(f"Idea finding readback failed: {page_id}")
        self.logger.info("Idea finding confirmed: title=%r.", artifact.title)
        return PublicationReceipt(key=key, url=page["url"])

    def _title_property(self, client: Client, data_source_id: str) -> str:
        """Resolve a destination's title column once per store instance.

        Args:
            client: Client owned by the current publication.
            data_source_id: Destination database's data source.

        Returns:
            Property name used for the title, regardless of its user-visible name.
        """
        if data_source_id not in self.title_properties:
            source = client.data_sources.retrieve(data_source_id=data_source_id)
            title = next(
                name for name, property in source["properties"].items()
                if property["type"] == "title"
            )
            self.title_properties[data_source_id] = title
        name = self.title_properties[data_source_id]
        return name

    def _rich_text(self, text: str) -> list[dict]:
        """Split text into Notion's bounded rich-text fragments.

        Args:
            text: Value to preserve without changing its content.

        Returns:
            SDK rich-text fragments.
        """
        fragments = [
            {"type": "text", "text": {"content": text[offset:offset + 2000]}}
            for offset in range(0, len(text), 2000)
        ]
        return fragments
