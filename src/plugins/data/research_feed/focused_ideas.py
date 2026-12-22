"""Read opt-in paper watches from the existing Notion Ideas data source."""

import re

from assistant.components.recommendations.focused import (
    MAX_FOCUSED_TOPICS,
    FocusedIdea,
    FocusedIdeaContext,
    FocusedTopic,
)
from assistant.components.recommendations.focused_queries import public_search_phrase
from logger import get_logger
from plugins._shared.notion.catalog import metadata
from plugins._shared.notion.client import Client
from plugins._shared.notion.schema import ensure_checkbox, ensure_rich_text
from plugins.coordination.brainstorm.notion import (
    ACTIVE_STATES, NOTE_FIELDS, QUESTION_FIELDS, excerpt, field_or_section, is_active,
)
from plugins.data.project_steward.cards import NEXT, PROGRESS
from plugins.data.project_steward.links import uuid
from plugins.data.sources.notion import plain_text


WATCH = "Daily Paper Watch"
PUBLIC_TOPIC = "Public Paper Topic"
FOCUSED_ACTIVE_STATES = ACTIVE_STATES | {"developing", "testing"}
FOCUSED_QUESTION_FIELDS = QUESTION_FIELDS + ("待解决问题", "待解决的问题")
RESEARCH_FIELDS = frozenset(FOCUSED_QUESTION_FIELDS + NOTE_FIELDS + (
    "idea", "description", "summary", "background", "motivation", "hypothesis", "hypotheses", "notes",
    "method", "methods", "approach", "observations", "results", "preliminary results", "limitations",
    "problems", "next steps", "direction", "directions", "possible directions", "research direction",
    "想法", "描述", "摘要", "背景", "动机", "假设", "笔记", "方法", "观察", "实验", "初步结果", "结果",
    "局限", "问题", "下一步", "研究方向", "可能方向",
))
_ATTACHMENTS = re.compile(
    r"(?is)<(?:file|image|video|audio|pdf|attachment)\b[^>]*>(?:.*?</(?:file|image|video|audio|pdf|attachment)>|\s*)"
    r"|<[^>]+>|!?\[[^\]\n]*\]\([^\n]*?\)|\b(?:https?://|file://|www\.)[^\s<>]+"
)
_HEADING = re.compile(r"^(#{1,6})\s+(.*)")
_FEEDBACK_LABELS = {
    "feedback", "result feedback", "human feedback", "user feedback", "researcher feedback",
    "反馈", "验收反馈", "结果反馈", "人工反馈", "用户反馈", "研究者反馈",
}
logger = get_logger("plugins.data.research_feed.focused_ideas")


def _is_feedback_label(value: str) -> bool:
    label = re.split(r"[:：]", value, maxsplit=1)[0].strip(" *\t-")
    return " ".join(label.casefold().split()) in _FEEDBACK_LABELS


def _record_text(markdown: str) -> str:
    """Take the Idea's text without following links or importing feedback sections."""
    lines = []
    feedback_level = 0
    for line in _ATTACHMENTS.sub("", markdown).splitlines():
        heading = _HEADING.match(line.strip())
        if heading:
            level = len(heading[1])
            if feedback_level and level <= feedback_level:
                feedback_level = 0
            if not feedback_level and _is_feedback_label(heading[2]):
                feedback_level = level
        if not feedback_level and not _is_feedback_label(line):
            lines.append(line)
    return "\n".join(lines).strip()


def _question_from_section(section: str) -> str:
    paragraphs = re.split(r"\n\s*\n", section)
    for paragraph in paragraphs:
        for sentence in re.split(r"(?<=[。！？])|(?<=[.!?])\s+", paragraph):
            question = " ".join(sentence.split())
            if question.endswith(("?", "？")) and 6 <= len(question) <= 600:
                return question
    return paragraphs[0]


class FocusedIdeas:
    def __init__(self, options) -> None:
        self.token = options.get("token", "")
        self.data_source_id = options.get("ideas_data_source_id", "")
        self.projects_id = uuid(options.get("projects_data_source_id"))

    def initialize_schema(self) -> None:
        if self.data_source_id:
            with Client(auth=self.token) as client:
                ensure_checkbox(client, self.data_source_id, WATCH)
                ensure_rich_text(client, self.data_source_id, PUBLIC_TOPIC)

    def list_public_topics(self) -> list[str]:
        """Read the explicit search phrases on recent active watches."""
        if not self.data_source_id:
            return []
        with Client(auth=self.token) as client:
            fields = client.data_sources.retrieve(data_source_id=self.data_source_id)["properties"]
            if (fields.get(WATCH, {}).get("type") != "checkbox"
                    or fields.get(PUBLIC_TOPIC, {}).get("type") != "rich_text"):
                return []
            batch = client.data_sources.query(
                data_source_id=self.data_source_id, page_size=25, result_type="page",
                filter={"and": [
                    {"property": WATCH, "checkbox": {"equals": True}},
                    {"property": PUBLIC_TOPIC, "rich_text": {"is_not_empty": True}},
                ]},
                sorts=[{"timestamp": "last_edited_time", "direction": "descending"}],
            )
        topics = []
        for page in batch["results"]:
            if not is_active(page, active_states=FOCUSED_ACTIVE_STATES):
                continue
            topic = public_search_phrase(plain_text(page["properties"].get(PUBLIC_TOPIC, {})))
            if topic and topic not in topics:
                topics.append(topic)
            if len(topics) == MAX_FOCUSED_TOPICS:
                break
        return topics

    def list_watched_ideas(self) -> tuple[list[FocusedIdeaContext], bool]:
        """Read a bounded research record for each eligible watch."""
        if not self.data_source_id:
            return [], False
        with Client(auth=self.token) as client:
            fields = client.data_sources.retrieve(data_source_id=self.data_source_id)["properties"]
            if WATCH not in fields:
                return [], False
            relations = [
                name for name in ("Project", "Projects")
                if self.projects_id and fields.get(name, {}).get("type") == "relation"
                and uuid(fields[name]["relation"].get("data_source_id")) == self.projects_id
            ]
            params = {
                "data_source_id": self.data_source_id,
                "page_size": 25,
                "result_type": "page",
                "filter": {"property": WATCH, "checkbox": {"equals": True}},
                "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}],
            }
            ideas, incomplete = [], False
            while True:
                batch = client.data_sources.query(**params)
                for page in batch["results"]:
                    context, missing_notes = self._idea_context(client, page, relations)
                    incomplete |= missing_notes
                    if context is not None:
                        ideas.append(context)
                        if len(ideas) == MAX_FOCUSED_TOPICS:
                            return ideas, incomplete
                if not batch["has_more"]:
                    return ideas, incomplete
                params["start_cursor"] = batch["next_cursor"]

    def _project_fields(self, client, props, relations) -> tuple[dict[str, str], bool]:
        """Read just the Gallery fields of up to two explicitly linked research projects."""
        linked = dict.fromkeys(
            page_id for name in relations for ref in props.get(name, {}).get("relation", [])
            if (page_id := uuid(ref.get("id")))
        )
        fields = {}
        incomplete = False
        for index, page_id in enumerate(list(linked)[:2], start=1):
            try:
                page = client.pages.retrieve(page_id=page_id)
                if (page.get("archived") or page.get("in_trash")
                        or uuid(page["parent"].get("data_source_id")) != self.projects_id):
                    continue
                card = page["properties"]
                if ((card.get("Type", {}).get("select") or {}).get("name") != "Research"
                        or (card.get("Status", {}).get("select") or {}).get("name") not in {"Active", "Planning"}):
                    continue
                for name in (PROGRESS, NEXT):
                    prop = card.get(name, {})
                    if prop.get("type") == "rich_text" and (text := _record_text(plain_text(prop))):
                        fields[f"project {index} {name}"] = text[:120]
            except Exception as exc:
                logger.warning("Could not read a watched Idea's linked project card: %s.", type(exc).__name__)
                incomplete = True
        return fields, incomplete

    def _idea_context(self, client, page: dict, relations=()) -> tuple[FocusedIdeaContext | None, bool]:
        """Keep project cards inside the private record of an active, opted-in Idea."""
        props = page["properties"]
        if not props.get(WATCH, {}).get("checkbox") or not is_active(page, active_states=FOCUSED_ACTIVE_STATES):
            return None, False
        title, _ = metadata(page)
        if not (title.strip() and page.get("url")):
            return None, False
        public_topic = public_search_phrase(plain_text(props.get(PUBLIC_TOPIC, {})).strip())
        fields = {}
        remaining = 1800
        for name, prop in props.items():
            field = " ".join(name.casefold().split())
            if prop["type"] != "rich_text" or field not in RESEARCH_FIELDS:
                continue
            value = _record_text(plain_text(prop))
            if value:
                note = value[:min(600, remaining)]
                fields[field] = note
                remaining -= len(note)
                if not remaining:
                    break
        try:
            body = _record_text(client.pages.retrieve_markdown(page_id=page["id"])["markdown"])
            missing_notes = False
        except Exception as exc:
            logger.warning("Could not read a watched Idea's page notes: %s.", type(exc).__name__)
            body, missing_notes = "", True
        project_fields, incomplete = self._project_fields(client, props, relations)
        fields.update(project_fields)
        missing_notes |= incomplete
        if not (body or fields or public_topic):
            return None, missing_notes
        context = FocusedIdeaContext(
            idea=FocusedIdea(title=title.strip(), url=page["url"], page_id=page["id"]),
            public_topic=public_topic,
            notes=excerpt(body, 4800),
            research_fields=fields,
        )
        return context, missing_notes

    def list_topics(self) -> list[FocusedTopic]:
        """Read the historical topic shape for the retained DBOS step."""
        if not self.data_source_id:
            return []
        with Client(auth=self.token) as client:
            fields = client.data_sources.retrieve(data_source_id=self.data_source_id)["properties"]
            if WATCH not in fields or PUBLIC_TOPIC not in fields:
                return []
            params = {
                "data_source_id": self.data_source_id,
                "page_size": 25,
                "result_type": "page",
                "filter": {"and": [
                    {"property": WATCH, "checkbox": {"equals": True}},
                    {"property": PUBLIC_TOPIC, "rich_text": {"is_not_empty": True}},
                ]},
                "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}],
            }
            topics = []
            while True:
                batch = client.data_sources.query(**params)
                for page in batch["results"]:
                    topic = self._topic(client, page)
                    if topic is not None:
                        topics.append(topic)
                        if len(topics) == MAX_FOCUSED_TOPICS:
                            return topics
                if not batch["has_more"]:
                    return topics
                params["start_cursor"] = batch["next_cursor"]

    def _topic(self, client, page: dict) -> FocusedTopic | None:
        props = page["properties"]
        if not props.get(WATCH, {}).get("checkbox") or not is_active(page, active_states=FOCUSED_ACTIVE_STATES):
            return None
        public_topic = plain_text(props.get(PUBLIC_TOPIC, {})).strip()
        # Use only one explicitly supplied phrase; reject URLs and pasted paragraphs.
        if not re.fullmatch(r"[\w .,&/+()'’-]{2,100}", public_topic) or not any(
            letter.isalpha() for letter in public_topic
        ):
            return None
        title, fields = metadata(page)
        question = field_or_section(fields, "", FOCUSED_QUESTION_FIELDS)
        if not question:
            body = client.pages.retrieve_markdown(page_id=page["id"])["markdown"]
            section = field_or_section({}, body, FOCUSED_QUESTION_FIELDS)
            question = _question_from_section(section)
        question = " ".join(question.split())
        if not (title and page.get("url") and 6 <= len(question) <= 600):
            return None
        return FocusedTopic(idea=FocusedIdea(title=title, url=page["url"], page_id=page["id"]),
                            public_topic=public_topic, question=question)
