"""Find active research threads and bounded, attributable evidence for each review."""

from hashlib import sha256
import json

from assistant.components.coordination.project_steward.models import ProjectEvent, ReviewSource
from plugins._shared.notion.catalog import metadata, terms
from plugins._shared.notion.client import Client
from plugins._shared.notion.excerpts import prompt_data
from plugins.coordination.brainstorm.notion import ACTIVE_STATES, is_active

from .cards import CARD_FIELDS
from .context import excerpt
from .links import durable_markdown, markdown_references, uuid


_ACTIVE = ACTIVE_STATES | {"testing", "developing"}
_RECENT = [{"timestamp": "last_edited_time", "direction": "descending"}]
_MAX_EVIDENCE = 8


def _eligible(page: dict, kind: str) -> bool:
    """Limit seed selection to live Ideas and ongoing Projects."""
    if page.get("in_trash") or page.get("archived"):
        return False
    if kind == "idea":
        return is_active(page, active_states=_ACTIVE)
    if kind == "project":
        return (page["properties"]["Status"].get("select") or {}).get("name") in {"Active", "Planning"}
    return True


def _review_metadata(page: dict, kind: str) -> tuple[str, dict[str, str]]:
    """Keep the Gallery projection out of evidence and review identities."""
    title, fields = metadata(page)
    if kind == "project":
        for field in CARD_FIELDS:
            fields.pop(field, None)
    return title, fields


def _note(client: Client, kind: str, page: dict) -> ReviewSource:
    """Read one page, retaining review status separately from any generated report."""
    title, fields = _review_metadata(page, kind)
    if kind == "workbench":
        lifecycle = ("Status", "Human Review", "Result Review", "Source Kind", "Source", "Human Instruction", "Result Feedback")
        fields = {key: fields[key] for key in lifecycle if key in fields}
    details = "\n".join(f"{key}: {value}" for key, value in fields.items() if key != "Steward Key")
    body = client.pages.retrieve_markdown(page_id=page["id"])
    text = durable_markdown(body["markdown"])
    limit = 10000 if kind in {"idea", "project"} else 2400
    return ReviewSource(
        collection=kind, page_id=uuid(page["id"]), revision=page["last_edited_time"],
        title=title or "Untitled", url=page["url"], text=prompt_data(details[:1800] + "\n" + excerpt(text, limit)),
        status=fields.get("Status", ""), human_review=fields.get("Human Review", ""),
        result_review=fields.get("Result Review", ""),
        truncated=bool(len(details) > 1800 or len(text) > limit or body["truncated"] or body["unknown_block_ids"]),
    )


class ReviewLibrary:
    """Read only configured Notion collections. Never provision a source during review."""

    def __init__(self, options):
        """Bind optional evidence collections without requiring new credentials."""
        self.token = options["token"]
        self.sources = {
            kind: source for kind, key in (
                ("idea", "ideas"), ("project", "projects"), ("workbench", "workbench"),
                ("knowledge", "knowledge"), ("paper", "papers"), ("spark", "sparks"),
            ) if (source := uuid(options.get(key + "_data_source_id")))
        }

    def seeds(self, page_id: str | None, cursors: dict[str, str]) -> dict:
        """Rotate through active records, or check a manually selected page."""
        with Client(auth=self.token) as client:
            if page_id:
                page = client.pages.retrieve(page_id=page_id)
                kind = self._kind(page)
                if kind not in ("idea", "project") or not _eligible(page, kind):
                    raise ValueError("Choose an active Idea or an Active/Planning Project")
                return {"seeds": [(kind, uuid(page["id"]))], "catalog_truncated": False}

            selected = []
            truncated = False
            for kind, limit in (("idea", 2), ("project", 1)):
                if kind not in self.sources:
                    continue
                batch = client.data_sources.query(
                    data_source_id=self.sources[kind], sorts=_RECENT, page_size=100, result_type="page",
                )
                truncated |= batch["has_more"]
                ids = [uuid(page["id"]) for page in batch["results"] if _eligible(page, kind)]
                # Use stable page order across edits. Start on the most recent record initially.
                if ids:
                    start = cursors.get(kind)
                    first = ids[0]
                    ids.sort()
                    offset = ids.index(start) + 1 if start in ids else ids.index(first)
                    selected.extend((kind, ref) for ref in (ids[offset:] + ids[:offset])[:limit])
            return {"seeds": selected, "catalog_truncated": truncated}

    def _kind(self, page: dict) -> str | None:
        """Recognize a page only under a configured parent."""
        parent = uuid(page["parent"].get("data_source_id"))
        return next((kind for kind, source in self.sources.items() if source == parent), None)

    def event(self, kind: str, page_id: str) -> ProjectEvent | None:
        """Fingerprint the actual evidence, not the scheduled date."""
        with Client(auth=self.token) as client:
            page = client.pages.retrieve(page_id=page_id)
            if self._kind(page) != kind or not _eligible(page, kind):
                return None
            seed = _note(client, kind, page)
            evidence, truncated = self._history(client, seed)

        # A Project's own appended review must not recursively trigger another review.
        identity = [kind, page_id, seed.revision if kind == "idea" else _review_metadata(page, kind),
                    sorted((note.collection, note.page_id, note.revision) for note in evidence)]
        key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return ProjectEvent(
            phase="review", event_id=f"review:{key}", page_id=page_id, title=seed.title,
            source_url=seed.url, review_seed=seed, evidence=evidence, evidence_truncated=truncated,
            originating_project_ids=[page_id] if kind == "project" else [],
        )

    def current(self, client: Client, event: ProjectEvent) -> bool:
        """Reject stale review inputs before any project mutation."""
        for note in [event.review_seed, *event.evidence]:
            page = client.pages.retrieve(page_id=note.page_id)
            if (self._kind(page) != note.collection or not _eligible(page, note.collection)
                    or (note.collection != "project" and page["last_edited_time"] != note.revision)):
                # A Project seed is also the write target. The store compares its full
                # snapshot and reconciles any earlier partial append during recovery.
                return False
        return True

    def _history(self, client: Client, seed: ReviewSource) -> tuple[list[ReviewSource], bool]:
        """Prioritize direct lineage and allow older topical hits from each collection."""
        keywords = terms(seed.title)[:6]
        references = markdown_references(seed.text)
        selected = {}
        inspected = {}
        ranked = []
        truncated = False
        for kind, source in self.sources.items():
            if kind in {"idea", "project"}:
                continue
            columns = client.data_sources.retrieve(data_source_id=source)["properties"]
            title_key = next(name for name, prop in columns.items() if prop["type"] == "title")
            filters = [{"property": title_key, "title": {"contains": word}} for word in keywords]
            if kind == "workbench" and columns.get("Source", {}).get("type") == "rich_text":
                filters.insert(0, {"property": "Source", "rich_text": {"contains": seed.page_id.replace("-", "")}})
            if kind == "workbench" and columns.get("Source Kind", {}).get("type") == "rich_text":
                # BrainStorm may cite a different seed in Source but the Idea in the proposal body.
                recent = client.data_sources.query(
                    data_source_id=source, sorts=_RECENT, page_size=8, result_type="page",
                    filter={"property": "Source Kind", "rich_text": {"equals": "brainstorm"}},
                )
                truncated |= recent["has_more"]
                for page in recent["results"]:
                    if _eligible(page, kind):
                        note = _note(client, kind, page)
                        inspected[note.page_id] = note
                        if seed.page_id in markdown_references(note.text) or seed.title.casefold() in note.text.casefold():
                            ranked.append((100, note.revision, kind, note.page_id, page))
            batch = client.data_sources.query(
                data_source_id=source, sorts=_RECENT, page_size=24, result_type="page",
                **({"filter": {"or": filters}} if filters else {}),
            )
            truncated |= batch["has_more"]
            for page in batch["results"]:
                if not _eligible(page, kind):
                    continue
                title, fields = metadata(page)
                ref = uuid(page["id"])
                direct = ref in references or seed.page_id in markdown_references(fields.get("Source", ""))
                score = sum(word in title.casefold() for word in keywords) + 100 * direct
                if score:
                    ranked.append((score, page["last_edited_time"], kind, ref, page))
        ranked.sort(key=lambda row: row[:2], reverse=True)
        for _, _, kind, ref, page in ranked:
            selected.setdefault(kind, (ref, page))
        hits = {ref: (kind, page) for kind, (ref, page) in selected.items()}
        for _, _, kind, ref, page in ranked:
            if len(hits) == _MAX_EVIDENCE:
                break
            hits.setdefault(ref, (kind, page))
        notes = [inspected.get(ref) or _note(client, kind, page) for ref, (kind, page) in hits.items()]
        return notes, truncated or len({row[3] for row in ranked}) > len(hits)
