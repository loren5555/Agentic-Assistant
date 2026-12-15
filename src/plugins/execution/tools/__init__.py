"""Declare which MCP tools each role may use across model providers."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

SourceTool = Literal["search_arxiv", "recommend_aminer"]


class RoleTools(BaseModel):
    """Limit supplied-material work to arithmetic and research to public sources."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    worker: list[Literal["calculate"]] = ["calculate"]
    collector: list[SourceTool] = ["search_arxiv", "recommend_aminer"]
    brainstorm: list[SourceTool] = ["search_arxiv", "recommend_aminer"]
    investigator: list[SourceTool] = ["search_arxiv", "recommend_aminer"]
