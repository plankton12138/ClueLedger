"""写作工作台路由的请求体。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "ChapterRenameRequest",
    "ProseRenameRequest",
    "ProseSaveRequest",
]


class ChapterRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    expected_plan_revision: str | None = Field(default=None, max_length=64)
    request_key: str = Field(min_length=1, max_length=200)


class ProseRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=200)
    expected_digest: str = Field(min_length=1, max_length=128)


class ProseSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    expected_digest: str = Field(min_length=1, max_length=128)
    author_note: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=8)
    draft_revision: str = Field(default="", max_length=100)
    edit_session_id: str = Field(default="", max_length=128)
    request_key: str = Field(min_length=1, max_length=200)
