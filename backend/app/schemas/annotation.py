"""Round 17: request bodies of the personal slide-annotation API (camelCase over the wire)."""
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

COLOR = r"^#[0-9a-fA-F]{6}$"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)


class Point(_In):
    x: float
    y: float


class AnnotationCreate(_In):
    id: uuid.UUID  # client-generated: makes a retried save idempotent
    page_number: int = Field(ge=1, le=10000)
    kind: Literal["pen", "highlighter", "text"]
    color: str = Field(pattern=COLOR)
    size: int = Field(ge=1, le=20)
    points: list[Point] = Field(min_length=1, max_length=2000)
    text: str | None = Field(default=None, max_length=500)


class AnnotationUpdate(_In):
    color: str | None = Field(default=None, pattern=COLOR)
    size: int | None = Field(default=None, ge=1, le=20)
    points: list[Point] | None = Field(default=None, min_length=1, max_length=2000)
    text: str | None = Field(default=None, max_length=500)


class AnnotationClear(_In):
    page_number: int = Field(ge=1, le=10000)
