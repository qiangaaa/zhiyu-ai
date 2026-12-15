from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class InviteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code_hint: str
    note: str | None
    max_uses: int
    used_count: int
    expires_at: datetime | None
    disabled: bool
    created_by: str | None
    created_at: datetime


class InviteCreate(BaseModel):
    note: str | None = Field(default=None, max_length=120)
    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


class InvitePatch(BaseModel):
    disabled: bool


class RegistrationSettingsOut(BaseModel):
    allow_self_registration: bool
    require_invite: bool
    active_invite_count: int  # 仅统计数据库邀请码，不含 .env 主码
    master_code_configured: bool  # .env 应急通道，不落库也不展示


class RegistrationSettingsPatch(BaseModel):
    allow_self_registration: bool | None = None
    require_invite: bool | None = None
