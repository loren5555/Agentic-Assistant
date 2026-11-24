"""Publish organized paper and knowledge briefs while retaining human notes."""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from html import escape
from urllib.parse import urlsplit

from plugins._shared.notion.client import Client
from assistant.components.data.version import PageVersion
from assistant.components.coordination.resolver import DestinationUnavailable, TargetChanged

from assistant.components.recommendations.discovery.identity import candidate_identity
from assistant.components.recommendations.discovery.models import PaperCandidate
from assistant.components.execution.briefer.models import ReadingBrief, ReadingMaterial
from assistant.components.data.publisher.models import BriefPublicationReceipt
from assistant.components.data.publisher.protocol import BriefPublisherProtocol
from plugins.data.recommendation_tags.notion import RecommendationTags, RELATION, relation
from logger import get_logger, trace_call
from plugins._shared.notion.config import SourceCollectionSettings
from plugins._shared.notion.markdown import page_markdown
from plugins._shared.notion.schema import ensure_rich_text, ensure_checkbox

BRIEF_START = "## Assistant brief"
BRIEF_END = "## End of assistant brief"


def rich_text(text: str) -> list[dict]:
    """Represent long text using Notion's bounded rich-text fragments.

    Args:
        text: Property content to preserve.

    Returns:
        SDK rich-text objects.
    """
    fragments = [
        {"type": "text", "text": {"content": text[offset:offset + 2000]}}
        for offset in range(0, len(text), 2000)
    ]
    return fragments


@dataclass
class Destination:
    data_source_id: str
    title_name: str
    key: str
    property_name: str
    property_value: dict
    bibliographic_properties: dict
    page: dict | None
    schema: dict


class BriefPublisher(BriefPublisherProtocol):
    """Publish one source-linked brief while preserving human-owned page content."""

    def __init__(self, options: Mapping[str, object]) -> None:
        """Bind organized destination settings without opening a connection.

        Args:
            options: Notion settings from YAML.
        """
        self.settings = SourceCollectionSettings.model_validate(options)
        self.catalog = RecommendationTags(options)
        self.record_maintenance = None
        self.logger = get_logger("plugins.data.publisher.notion.briefs")

    @trace_call("component", "publisher.edit_page")
    def publish(self, capture: ReadingMaterial, brief: ReadingBrief, *, artifact_key: str | None = None,
                mark_notero: bool = True, target_page_id: str | None = None,
                contribution: str = "work", edition: str | None = None, target_revision: str = "", target_version: PageVersion | None = None) -> BriefPublicationReceipt:
        """Create or replace only the assistant-owned brief section.

        Args:
            capture: Source identity, actual evidence, and current content version.
            brief: Organized paper or knowledge content.
            artifact_key: Stable identity for an independently retained paper without a known URL.

        Returns:
            Verified output identity and represented source version.
        """
        if brief.destination == "proposal":
            raise ValueError("Proposal captures must be submitted through Workbench")
        if brief.evidence_level == "full_text" and not capture.full_text_verified:
            raise ValueError(f"Full-text acquisition was not verified: {capture.url}")

        section = self._brief_section(capture, brief)
        incremental = contribution != "work"
        marker = f"Publication reference: {edition}" if edition else ""
        details = f"<details>\n<summary>Publication details</summary>\n\t{marker}\n</details>"
        if marker and not incremental:
            section = section.replace("\n\n### Personal notes", f"\n\n{details}\n\n### Personal notes")
        if incremental:
            if not marker:
                raise ValueError("An incremental publication requires its durable contribution key")
            heading = "### " + brief.title if contribution == "discussion" else "## " + brief.title
            section = f"{heading}\n\n{brief.content}\n\n[Source]({capture.url})\n\n{details}"
        # Source identity locates the page; the receipt identifies this exact
        # source version and report. Neither depends on Notion's Markdown export.
        publication_key = "brief:" + (edition or capture.fingerprint)
        self.logger.info(
            'kind=script provider=notion Publishing organized capture: title=%r destination=%s evidence=%s.',
            brief.title,
            brief.destination,
            brief.evidence_level,
            extra={"details": {'source_page': capture.page_id}},
        )
        with Client(auth=self.settings.token) as client:
            destination = self._destination(client, capture, brief.destination, brief.title, artifact_key, target_page_id)
            existing = destination.page
            reading_properties = {}
            if brief.destination == "papers":
                existing_properties = existing["properties"] if existing else {}
                reading_properties = self._reading_properties(capture, brief, destination.schema, existing_properties)
                if existing_properties and not existing_properties.get("Paper Key", {}).get("rich_text"):
                    reading_properties["Paper Key"] = destination.bibliographic_properties["Paper Key"]
                if not existing_properties.get(RELATION, {}).get("relation"):
                    ids = capture.metadata.get(RELATION) or self.catalog.resolve(brief.reading.directions)
                    if ids:
                        reading_properties[RELATION] = relation(ids)

            if existing:
                page_id = existing["id"]
                confirmed = self._publication_key(existing) == publication_key
                if confirmed:
                    self.logger.info(
                        'kind=checkpoint Organized brief already confirmed: title=%r; preserving human notes.',
                        brief.title,
                        extra={"details": {"page": page_id}},
                    )
                else:
                    self.logger.debug(
                        'kind=script provider=notion Updating assistant brief: title=%r; human title and notes retained.',
                        brief.title,
                        extra={"details": {'page': page_id}},
                    )
                    body = page_markdown(client, page_id)
                    if incremental:
                        if marker not in body:
                            insert = {"content": "\n\n" + section, "position": {"type": "end"}}
                            if contribution == "discussion":
                                if "## Research discussion" in body.splitlines():
                                    insert = {"content": section, "after": "## Research discussion"}
                                else:
                                    insert["content"] = "\n\n## Research discussion\n\n" + section
                            client.pages.update_markdown(page_id=page_id, type="insert_content", insert_content=insert)
                    elif not marker or marker not in body:
                        changed = (PageVersion.from_notion(existing, "Version") != target_version if target_version
                                   else target_revision and existing["last_edited_time"] != target_revision)
                        if changed:
                            raise TargetChanged(f"Writing target changed since the manuscript was prepared: {brief.title}")
                        self._update_brief(client, page_id, body, section)
            else:
                if contribution == "discussion":
                    # A verified finding may reach the library before the original paper is organized.
                    # Keep a replaceable paper record above it so later intake can supply the reading note.
                    paper_url = brief.reading.paper_url or capture.metadata.get("URL")
                    citation = f"[{brief.title}]({paper_url})" if paper_url else brief.title
                    lead = brief.reading.abstract or citation
                    record = brief.model_copy(update={"content": lead, "evidence_level": "abstract" if brief.reading.abstract else "metadata"})
                    section = self._brief_section(capture, record) + "\n\n## Research discussion\n\n" + section
                self.logger.debug("kind=script provider=notion Creating organized %s page.", brief.destination,
                                  extra={"details": {"source_page": capture.page_id}})
                properties = {
                    destination.title_name: {"title": rich_text(brief.title)},
                    destination.property_name: destination.property_value,
                    **destination.bibliographic_properties,
                    **reading_properties,
                }
                if brief.destination == "papers":
                    properties["Source Type"] = {"select": {"name": capture.metadata.get("Source Type") or {"notero": "Zotero", "simpread": "SimpRead", "inbox": "Inbox"}[capture.kind]}}
                page = client.pages.create(
                    parent={"type": "data_source_id", "data_source_id": destination.data_source_id},
                    properties=properties, markdown=section,
                )
                page_id = page["id"]
                confirmed = False

            # Confirm only after the body API succeeds. Lost acknowledgements
            # reuse the same page, and a matching receipt never rewrites content.
            if not confirmed:
                properties = {
                    destination.property_name: destination.property_value,
                    "Publication Key": {"rich_text": rich_text(publication_key)},
                }
                if existing and brief.destination == "knowledge":
                    properties.pop(destination.property_name)
                if brief.destination == "papers":
                    if existing and existing_properties.get("Source Page", {}).get("url"):
                        properties.pop("Source Page")
                    properties["Brief Status"] = {"select": {"name": "Reviewed"}}
                client.pages.update(page_id=page_id, properties=properties)
            # Fill missing reading fields even when the body was already confirmed.
            # Nonempty human-edited fields are deliberately preserved.
            if existing and reading_properties:
                self.logger.info('Completing paper reading metadata: title=%r fields=%s.',
                                 brief.title, ", ".join(reading_properties))
                client.pages.update(page_id=page_id, properties=reading_properties)
            self.logger.debug(
                'kind=script provider=notion Verifying organized capture readback: destination=%s.',
                brief.destination,
                extra={"details": {'page': page_id}},
            )
            verified = client.pages.retrieve(page_id=page_id)
            if self._publication_key(verified) != publication_key:
                self.logger.error(
                    'kind=script provider=notion Organized capture confirmation failed: title=%r.',
                    brief.title,
                    extra={"details": {'page': page_id}},
                )
                raise ValueError(f"Brief publication key readback failed: {page_id}")
            receipt = BriefPublicationReceipt(page_id=page_id, url=verified["url"], key=destination.key, fingerprint=capture.fingerprint)
            if mark_notero and capture.kind == "notero" and brief.destination == "papers" and not artifact_key:
                # Confirm the destination first, including on publication retries.
                self.logger.info('Marking Notero entry as published to Papers: title=%r.', capture.title)
                source = client.pages.retrieve(page_id=capture.page_id)
                if not source["properties"]["Agent In Papers"]["checkbox"]:
                    updated = client.pages.update(page_id=capture.page_id,
                                                 properties={"Agent In Papers": {"checkbox": True}})
                    if self.record_maintenance:
                        from assistant.components.data.version import PageVersion
                        self.record_maintenance(PageVersion.from_notion(source, "Agent Version"),
                                                PageVersion.from_notion(updated, "Agent Version"))
                    source = client.pages.retrieve(page_id=capture.page_id)
                if not source["properties"]["Agent In Papers"]["checkbox"]:
                    raise ValueError(f"Notero Papers flag readback failed: {capture.page_id}")
                self.logger.info('Notero Papers flag verified: title=%r.', capture.title)
        self.logger.info(
            'kind=script provider=notion Organized capture readback verified: title=%r destination=%s.',
            brief.title,
            brief.destination,
            extra={"details": {'page': page_id, 'url': receipt.url}},
        )
        return receipt

    def locate(self, capture: ReadingMaterial, destination: str, title: str, artifact_key: str | None):
        """Resolve an existing canonical page before Writer receives its assignment."""
        with Client(auth=self.settings.token) as client:
            destination = self._destination(client, capture, destination, title, artifact_key, None)
        return destination.page["id"] if destination.page else None

    def _destination(self, client, capture, destination, title, artifact_key, target_page_id):
        """Use the same bibliographic and legacy keys before writing and at publication."""
        key = "capture:" + hashlib.sha256(capture.identity.encode()).hexdigest()
        paper_url = capture.metadata.get("URL") or capture.metadata.get("Link") or capture.metadata.get("Canonical URL")
        if not isinstance(paper_url, str) or not paper_url.startswith(("https://", "http://")):
            paper_url = ""
        legacy_key = key
        if artifact_key:
            key = "artifact:" + artifact_key
        if destination == "papers":
            doi = next((v for k, v in capture.metadata.items() if k.lower() == "doi" and isinstance(v, str)), "")
            if paper_url or doi:
                key = candidate_identity(PaperCandidate(id=key, title=title, url=paper_url, doi=doi))
        data_source_id = self.settings.papers_data_source_id
        property_name = "Source Page"
        property_value = {"url": capture.url}
        # Notion app/web URLs can differ while referring to the same raw page.
        page_filter = {
            "or": [
                {"property": property_name, "url": {"equals": capture.url}},
                {"property": property_name, "url": {"contains": capture.page_id}},
                {"property": property_name, "url": {"contains": capture.page_id.replace("-", "")}},
            ],
        }
        if destination == "knowledge":
            if not artifact_key:
                key = "knowledge:" + hashlib.sha256(f"{capture.identity}:{title.casefold()}".encode()).hexdigest()
            data_source_id = self.settings.knowledge_data_source_id
            property_name = "Archive Key"
            property_value = {"rich_text": rich_text(key)}
            page_filter = {"property": property_name, "rich_text": {"equals": key}}
        source = client.data_sources.retrieve(data_source_id=data_source_id)
        title_name = next(name for name, value in source["properties"].items() if value["type"] == "title")
        bibliographic_properties = {}
        if destination == "papers":
            # Matching URI/DOI links a re-imported source to its existing brief.
            matches, bibliographic_properties = self._bibliographic_matches(capture, source["properties"])
            legacy = page_filter
            if artifact_key:
                legacy = {"and": [
                    {"property": "Source Page", "url": {"equals": capture.url}},
                    {"property": title_name, "title": {"equals": title}},
                ]}
            page_filter = {"or": [{"property": "Paper Key", "rich_text": {"equals": key}}, *matches]}
            if paper_url:
                url_key = candidate_identity(PaperCandidate(id=key, title=title, url=paper_url))
                if url_key != key:
                    page_filter["or"].append({"property": "Paper Key", "rich_text": {"equals": url_key}})
            if paper_url and source["properties"].get("Link", {}).get("type") == "url":
                page_filter["or"].append({"property": "Link", "url": {"equals": paper_url}})
            if not artifact_key and legacy_key != key:
                page_filter["or"].append({"property": "Paper Key", "rich_text": {"equals": legacy_key}})
            if paper_url and url_key.startswith("arxiv:") and source["properties"].get("Link", {}).get("type") == "url":
                identifier = url_key.removeprefix("arxiv:")
                for scheme in ("https", "http"):
                    for path in ("abs/" + identifier, "pdf/" + identifier, "pdf/" + identifier + ".pdf"):
                        page_filter["or"].append({"property": "Link", "url": {"equals": f"{scheme}://arxiv.org/{path}"}})
            bibliographic_properties["Paper Key"] = {"rich_text": rich_text(key)}
        if destination == "knowledge" and not artifact_key:
            # Adopt earlier single-source archives and distinguish different works from one source.
            page_filter = {"or": [page_filter, {"and": [
                {"property": "Archive Key", "rich_text": {"equals": legacy_key}},
                {"property": title_name, "title": {"equals": title}},
            ]}]}
        if destination == "knowledge" and artifact_key:
            page_filter = {"or": [page_filter, {"property": "Archive Key", "rich_text": {"equals": artifact_key}}]}
        if target_page_id:
            from notion_client.errors import APIResponseError
            try:
                target = client.pages.retrieve(page_id=target_page_id)
            except APIResponseError as exc:
                if exc.status == 404:
                    raise DestinationUnavailable(f"Writing target is unavailable: {title}") from exc
                raise
            parent = target.get("parent", {}).get("data_source_id", "").replace("-", "")
            if target.get("in_trash") or target.get("archived") or parent != data_source_id.replace("-", ""):
                raise DestinationUnavailable(f"The destination for {title} has moved or was archived")
            if destination == "papers":
                fragments = target["properties"].get("Paper Key", {}).get("rich_text", [])
                existing_key = "".join(part["plain_text"] for part in fragments)
                scheme = key.partition(":")[0]
                if scheme in {"doi", "arxiv", "openreview"} and existing_key.startswith(scheme + ":") and existing_key != key:
                    raise ValueError(f"The selected page identifies a different paper: {title}")
            response = {"results": [target]}
        else:
            response = client.data_sources.query(data_source_id=data_source_id, filter=page_filter, page_size=2)
        if destination == "papers" and not response["results"]:
            # Adopt an existing unkeyed page only if its legacy identity matches.
            legacy_filter = {"and": [{"property": "Paper Key", "rich_text": {"is_empty": True}}, legacy]}
            response = client.data_sources.query(data_source_id=data_source_id, filter=legacy_filter, page_size=2)
        self.logger.debug(
            'kind=script provider=notion Organized-output lookup: matches=%d.',
            len(response['results']),
            extra={"details": {'source_page': capture.page_id}},
        )
        if len(response["results"]) > 1:
            raise ValueError(f"Multiple library pages match {title}: " +
                             ", ".join(page["url"] for page in response["results"]))
        return Destination(data_source_id, title_name, key, property_name, property_value, bibliographic_properties,
                           next(iter(response["results"]), None), source["properties"])

    def _publication_key(self, page: dict) -> str:
        """Read a publication receipt independently of page Markdown.

        Args:
            page: Destination properties returned by a query or retrieval.

        Returns:
            Report receipt, or an empty string for an unconfirmed page.
        """
        fragments = page["properties"].get("Publication Key", {}).get("rich_text", [])
        key = "".join(fragment["plain_text"] for fragment in fragments)
        return key

    @trace_call("component", "captures.initialize_schema")
    def initialize_schema(self) -> None:
        """Add destination receipts and the visible Notero publication flag."""
        destinations = {self.settings.papers_data_source_id, self.settings.knowledge_data_source_id}
        with Client(auth=self.settings.token) as client:
            for data_source_id in sorted(destinations - {""}):
                ensure_rich_text(client, data_source_id, "Publication Key")
            if self.settings.papers_data_source_id:
                ensure_rich_text(client, self.settings.papers_data_source_id, "Reading Summary")
                ensure_rich_text(client, self.settings.papers_data_source_id, "Paper Key")
            if self.settings.notero_data_source_id:
                ensure_checkbox(client, self.settings.notero_data_source_id, "Agent In Papers")

    def _reading_properties(self, capture: ReadingMaterial, brief: ReadingBrief,
                            schema: dict, existing: dict) -> dict:
        """Fill empty reading properties while preserving human-owned values.

        Args:
            capture: Original source metadata.
            brief: Evidence-grounded reading metadata.
            schema: Available destination property definitions.
            existing: Current destination values, or an empty mapping on creation.

        Returns:
            Nonempty supported property updates, excluding citation metadata.
        """
        metadata = capture.metadata
        reading = brief.reading
        values = {
            "Original Title": capture.title,
            "Authors": metadata.get("Authors"),
            "Abstract": metadata.get("Abstract") or reading.abstract,
            "Reading Summary": reading.summary,
            "Date": metadata.get("Date") or reading.publication_date,
            "Publication": metadata.get("Publication") or metadata.get("Proceedings Title") or reading.publication,
            "Year": metadata.get("Year"),
            "Keywords": reading.keywords or metadata.get("Keywords"),

            "Link": metadata.get("URL") or metadata.get("Link") or metadata.get("Canonical URL"),
            "Code": metadata.get("Code") or reading.code_url,
        }
        properties = {}
        for name, value in values.items():
            if not value or name not in schema:
                continue
            kind = schema[name]["type"]
            if existing.get(name, {}).get(kind):
                continue
            if kind == "rich_text" and isinstance(value, str):
                properties[name] = {kind: rich_text(value)}
            elif kind == "number" and isinstance(value, (int, float)):
                properties[name] = {kind: value}
            elif kind == "url" and isinstance(value, str) and value.startswith(("https://", "http://")):
                properties[name] = {kind: value}
            elif kind == "multi_select" and isinstance(value, list):
                names = list(dict.fromkeys(v.strip() for v in value if isinstance(v, str) and v.strip()))
                names = [v for v in names if v.lower() not in {"ai-processed", "notion"}]
                if names:
                    properties[name] = {kind: [{"name": v.replace(",", ";")[:100]} for v in names[:20]]}
        return properties

    def _bibliographic_matches(self, capture: ReadingMaterial, schema: dict) -> tuple[list[dict], dict]:
        """Use available Zotero URI and DOI columns without inventing schema.

        Args:
            capture: Original bibliographic metadata.
            schema: Actual destination property definitions.

        Returns:
            Additional identity query clauses and properties for new entries.
        """
        values = {}
        for name, value in capture.metadata.items():
            normalized = name.lower().replace(" ", "").replace("_", "")
            if normalized in {"zoterouri", "doi"} and isinstance(value, str) and value:
                values[normalized] = value

        matches = []
        properties = {}
        for name, definition in schema.items():
            normalized = name.lower().replace(" ", "").replace("_", "")
            value = values.get(normalized)
            property_type = definition["type"]
            if value is None or property_type not in {"url", "rich_text"}:
                continue
            variants = [value]
            if normalized == "doi":
                doi = value.removeprefix("https://doi.org/").removeprefix("http://doi.org/").removeprefix("doi:").strip()
                variants = list(dict.fromkeys([value, doi, "https://doi.org/" + doi]))
                if property_type == "url":
                    value = "https://doi.org/" + doi
            for variant in variants:
                matches.append({"property": name, property_type: {"equals": variant}})
            properties[name] = {property_type: value if property_type == "url" else rich_text(value)}
        return matches, properties

    def _brief_section(self, capture: ReadingMaterial, brief: ReadingBrief, key: str = "") -> str:
        """Render the only section owned by automated paper/article intake.

        Args:
            capture: Original provenance and content version.
            brief: Grounded organized report.
            key: Stable publication identity.

        Returns:
            Clearly bounded Markdown section.
        """
        link = brief.reading.paper_url or capture.metadata.get("URL") or capture.metadata.get("Link")
        primary = ""
        if brief.destination == "papers" and isinstance(link, str) and link.startswith(("https://", "http://")):
            primary = f"[Original paper]({link}) · "
        content = brief.content
        heading, _, rest = content.partition("\n")
        if heading == f"# {brief.title}":
            content = rest.lstrip("\n")
        if brief.destination == "papers":
            pdf = capture.metadata.get("PDF URL") or capture.metadata.get("PDF") or link
            if isinstance(pdf, str) and pdf.startswith(("https://", "http://")):
                path = urlsplit(pdf)
                if path.path.lower().endswith(".pdf") or (path.hostname == "arxiv.org" and path.path.startswith("/pdf/")):
                    content += f'\n\n<pdf src="{escape(pdf, quote=True)}">Original paper</pdf>'
        section = (f"## Reading note\n\n{content}\n\n"
                   f"{primary}[Source]({capture.url}) · Evidence: {brief.evidence_level}\n\n"
                   "### Personal notes")
        return section

    def _update_brief(self, client: Client, page_id: str, body: str, section: str) -> None:
        """Replace an exact owned region, never the entire destination page.

        Args:
            client: Connection owned by the publication operation.
            page_id: Destination page identifier.
            body: Current complete page Markdown.
            section: New assistant-owned report.
        """
        start_label, end_label = BRIEF_START, BRIEF_END
        if "## Reading note" in body or "### Personal notes" in body:
            start_label, end_label = "## Reading note", "### Personal notes"
        if start_label not in body and end_label not in body:
            self.logger.debug(
                'kind=script provider=notion Appending assistant brief to existing page.',
                extra={"details": {'page': page_id}},
            )
            client.pages.update_markdown(
                page_id=page_id, type="insert_content",
                insert_content={"content": section + "\n\n", "position": {"type": "start"}},
            )
            return
        if body.count(start_label) != 1 or body.count(end_label) != 1:
            raise ValueError(f"Ambiguous assistant brief boundaries: {page_id}")
        self.logger.debug(
            'kind=script provider=notion Replacing assistant-owned brief region.',
            extra={"details": {'page': page_id}},
        )
        start = body.index(start_label)
        end = body.index(end_label) + len(end_label)
        if body.index(end_label) < start:
            raise ValueError(f"Reversed assistant brief boundaries: {page_id}")
        old_section = body[start:end]
        if old_section != section:
            client.pages.update_markdown(
                page_id=page_id, type="update_content",
                update_content={"content_updates": [{"old_str": old_section, "new_str": section}]},
            )
