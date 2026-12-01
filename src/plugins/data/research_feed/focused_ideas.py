"""Read opt-in paper watches from the existing Notion Ideas data source."""

import re

from assistant.components.recommendations.focused import (
    MAX_FOCUSED_TOPICS,
    FocusedIdea,
    FocusedTopic,
)
from plugins._shared.notion.catalog import metadata
from plugins._shared.notion.client import Client
from plugins._shared.notion.schema import ensure_checkbox, ensure_rich_text
from plugins.coordination.brainstorm.notion import QUESTION_FIELDS, field_or_section, is_active
from plugins.data.sources.notion import plain_text


WATCH = "Daily Paper Watch"
PUBLIC_TOPIC = "Public Paper Topic"


class FocusedIdeas:
    def __init__(self, options) -> None:
        self.token = options.get("token", "")
        self.data_source_id = options.get("ideas_data_source_id", "")

    def initialize_schema(self) -> None:
        if self.data_source_id:
            with Client(auth=self.token) as client:
                ensure_checkbox(client, self.data_source_id, WATCH)
                ensure_rich_text(client, self.data_source_id, PUBLIC_TOPIC)

    def list_topics(self) -> list[FocusedTopic]:
        """Read eligible opted-in Ideas in most-recently-edited order."""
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
        if not props.get(WATCH, {}).get("checkbox") or not is_active(page):
            return None
        public_topic = plain_text(props.get(PUBLIC_TOPIC, {})).strip()
        # Use only one explicitly supplied phrase; reject URLs and pasted paragraphs.
        if not re.fullmatch(r"[\w .,&/+()'’-]{2,100}", public_topic) or not any(
            letter.isalpha() for letter in public_topic
        ):
            return None
        title, fields = metadata(page)
        question = field_or_section(fields, "", QUESTION_FIELDS)
        if not question:
            body = client.pages.retrieve_markdown(page_id=page["id"])["markdown"]
            # The dedicated heading and its first paragraph define the editorial question.
            question = field_or_section({}, body, QUESTION_FIELDS).split("\n\n", 1)[0]
        question = " ".join(question.split())
        if not (title and page.get("url") and 6 <= len(question) <= 600):
            return None
        return FocusedTopic(idea=FocusedIdea(title=title, url=page["url"], page_id=page["id"]),
                            public_topic=public_topic, question=question)
