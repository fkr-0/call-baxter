from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, HttpUrl


class ContextFieldSpec(BaseModel):
    name: str
    type: str
    description: str


class ContextSpec(BaseModel):
    required: list[ContextFieldSpec] = Field(default_factory=list)
    optional: list[ContextFieldSpec] = Field(default_factory=list)


class ActionDefinition(BaseModel):
    kind: str
    description: str
    expects: ContextSpec


class ActionInvocation(BaseModel):
    kind: str
    subject_ref: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)


class ActionResult(BaseModel):
    ok: bool
    code: str = 'ok'
    message: str | None = None
    outputs: dict[str, Any] = Field(default_factory=dict)


class WPMediaResponse(BaseModel):
    id: int
    source_url: HttpUrl | None = None


class WPPostResponse(BaseModel):
    id: int
    link: HttpUrl | None = None
    title: dict[str, Any] = Field(default_factory=dict)
    content: dict[str, Any] = Field(default_factory=dict)


class WPTermResponse(BaseModel):
    id: int
    name: str
    slug: str | None = None
