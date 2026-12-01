"""Shared reading vocabulary for newspaper candidates and retained papers.

Readers see the same Notion catalog. Their proposed matches become relations only
when the item is saved. Publishing or classifying a paper contributes no votes.
"""

from pydantic import BaseModel, Field
from assistant.runtime.agent_context import load_instructions


class DirectionTag(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    definition: str = Field(max_length=600)
    existing_id: str = ""


TAG_INSTRUCTIONS = load_instructions("tag-directions") + """
Classify into zero to three directions. Use exact catalog existing_id and name, including paused entries and synonyms. For an uncovered direction return a reusable definition and empty existing_id. Return an empty list when evidence is insufficient.
"""
