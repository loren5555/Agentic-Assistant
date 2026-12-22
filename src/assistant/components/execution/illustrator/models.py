"""A manuscript commission and its verified PNG or interactive document."""
from base64 import b64decode
from io import BytesIO
from typing import Annotated, Literal

from PIL import Image
from pydantic import BaseModel, Field, StringConstraints, model_validator


FigureId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MAX_ILLUSTRATIONS = 7
MAX_ILLUSTRATION_CALLS = 10
MAX_WIDTH = 1280
MAX_HEIGHT = 1600
MAX_PNG_BYTES = 2 * 1024 * 1024


def decode_preview_png(preview_png: str) -> bytes:
    """Validate the browser capture at generation and publication boundaries."""
    if len(preview_png) > 4 * ((MAX_PNG_BYTES + 2) // 3):
        raise ValueError("Oversized illustration")
    data = b64decode(preview_png, validate=True)
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("Oversized illustration")
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        if image.width > MAX_WIDTH or image.height > MAX_HEIGHT or image.is_animated:
            raise ValueError("Expected a bounded, single-frame illustration")
        image.verify()
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        canvas = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        if all(high - low < 8 for low, high in canvas.getextrema()):
            raise ValueError("Blank illustration")
    return data


class IllustrationRequest(BaseModel):
    """Identify the argument, interaction and observation the reader should connect."""

    id: FigureId
    purpose: RequiredText
    instructions: RequiredText
    expected_observation: RequiredText


class Illustration(BaseModel):
    """Carry a PNG and, for interactive figures, the offline document it depicts."""

    id: FigureId
    html: Annotated[str, StringConstraints(strip_whitespace=True)] = ""
    verification: RequiredText
    # Workbench publication keys include the serialized result. Keep old HTML
    # figures byte-for-byte stable when a suspended workflow resumes.
    format: Literal["static", "interactive"] = Field(default="interactive", exclude_if=lambda v: v == "interactive")
    preview_png: str = Field(default="", exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def check_delivery(self) -> "Illustration":
        """Accept historical interactive documents without a preview."""
        kind = getattr(self, "format", "interactive")
        if kind == "interactive" and not self.html:
            raise ValueError("Missing interactive HTML")
        if kind == "static" and (not self.preview_png or self.html):
            raise ValueError("Static figures require a PNG only")
        return self
