"""Research inputs and exploration reports shared by retrieval, synthesis and triage.

Research notes identify actual source pages and revisions. Candidate items describe
possible independent decisions. Their URLs travel with the claims into human review.
"""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pydantic.json_schema import SkipJsonSchema

from assistant.components.data.research_context import ResearchContext
from assistant.runtime.records import ExecutionProcess

BrainstormMode = Literal["material", "idea"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MARKDOWN_SOURCE_LINK = re.compile(r"\[[^\[\]\r\n]*\]\(((?:[^\s()<>]|\([^\s()<>]*\))+)\)")


class ResearchNote(BaseModel):
    page_id: str
    url: str
    title: str
    collection: Literal["paper", "knowledge", "idea", "spark", "workbench"]
    revision: str
    text: str


class BrainstormContext(BaseModel):
    mode: BrainstormMode
    seed: ResearchNote
    history: list[ResearchNote]
    research_context: list[ResearchContext] = Field(default_factory=list)


class CandidateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Text
    claim: Text
    evidence: list[Text] = Field(
        min_length=1, description="Plain HTTP(S) source URLs, one URL per entry."
    )
    next_step: Text

    @field_validator("evidence")
    @classmethod
    def check_sources(cls, values: list[str]) -> list[str]:
        sources = []
        for value in values:
            if link := MARKDOWN_SOURCE_LINK.fullmatch(value):
                value = link[1]
            url = urlsplit(value)
            if url.scheme not in {"https", "http"} or not url.hostname or url.username is not None:
                raise ValueError("Candidate evidence must contain source URLs")
            sources.append(value)
        return list(dict.fromkeys(sources))


class ExplorationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Text
    findings: list[Text]
    candidates: list[CandidateItem] = Field(max_length=6)
    limitations: list[Text]
    process: SkipJsonSchema[ExecutionProcess | None] = None
