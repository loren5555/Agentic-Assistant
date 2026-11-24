"""Page metadata used by workflows to validate the scope of a saved operation."""

import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, field_validator


class PageVersion(BaseModel):
    """Identify a stored revision consistently across Notion and local providers."""

    model_config = ConfigDict(frozen=True)
    page_id: str
    page_name: str
    last_modified_time: str
    page_version: int | None = None

    @field_validator("page_id")
    @classmethod
    def normalize_id(cls, value: str) -> str:
        try:
            return str(UUID(value))
        except ValueError:
            return value  # Local BrainStorm identifiers are opaque.

    @field_validator("last_modified_time")
    @classmethod
    def normalize_time(cls, value: str) -> str:
        try:
            time = datetime.fromisoformat(value)
        except ValueError:
            return value  # Older local records may carry an opaque revision.
        return time.astimezone(timezone.utc).isoformat() if time.tzinfo else value

    @classmethod
    def from_notion(cls, page: dict, version_property: str):
        props = page["properties"]
        title_prop = next((prop for prop in props.values() if prop.get("type") == "title"), {})
        title = "".join(entry.get("plain_text", entry.get("text", {}).get("content", ""))
                        for entry in title_prop.get("title", []))
        version = props.get(version_property, {}).get("number")
        if version is None and version_property == "Agent Version":
            version = 1
        return cls(page_id=page["id"], page_name=title, last_modified_time=page["last_edited_time"],
                   page_version=version)

    @property
    def identifier(self) -> str:
        fields = [self.page_id, self.page_name, self.last_modified_time, self.page_version]
        return str(uuid5(NAMESPACE_URL, json.dumps(fields, ensure_ascii=False)))
