"""系统公告数据契约。"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

NoticeCategory = Literal["update", "patch", "maintenance", "info"]


class SystemNoticeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    category: NoticeCategory = "update"
    summary: str = Field(default="", max_length=500)
    content: str = Field(min_length=1, max_length=20000)
    pinned: bool = False
    published: bool = False


class SystemNoticePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: NoticeCategory | None = None
    summary: str | None = Field(default=None, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=20000)
    pinned: bool | None = None
    published: bool | None = None


class SystemNoticeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    category: NoticeCategory
    summary: str
    content: str
    pinned: bool
    published: bool
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime
