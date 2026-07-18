from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, HttpUrl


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
