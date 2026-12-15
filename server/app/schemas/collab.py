"""协作好友申请数据契约。"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FriendRequestStatus = Literal["pending", "accepted", "rejected", "cancelled"]
FriendRequestDirection = Literal["incoming", "outgoing"]


class CollabUserBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    department: str | None = None
    employee_no: str | None = None


class FriendRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to_user_id: str = Field(min_length=1, max_length=36)
    message: str | None = Field(default=None, max_length=200)

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str | None) -> str | None:
        """去除好友申请附言首尾空白，空字符串转为 None。"""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class FriendRequestOut(BaseModel):
    id: str
    from_user_id: str
    to_user_id: str
    message: str | None
    status: FriendRequestStatus
    created_at: datetime
    handled_at: datetime | None
    from_user: CollabUserBrief
    to_user: CollabUserBrief


class CollabFriendOut(BaseModel):
    friendship_id: str
    user: CollabUserBrief
    created_at: datetime


class BlockCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=36)


class CollabBlockOut(BaseModel):
    id: str
    user: CollabUserBrief
    created_at: datetime
