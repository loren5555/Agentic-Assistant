"""The writer's commission and its corresponding offline HTML document."""
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints


FigureId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class IllustrationRequest(BaseModel):
    """Identify the argument, interaction and observation the reader should connect."""

    id: FigureId
    purpose: RequiredText
    instructions: RequiredText
    expected_observation: RequiredText


class Illustration(BaseModel):
    """Carry a standalone document and an account of the checks actually performed."""

    id: FigureId
    html: RequiredText
    verification: RequiredText
