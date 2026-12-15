from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _validate_password(v: str) -> str:
    v = v.strip()
    if len(v) < 8 or len(set(v)) == 1:
        raise ValueError("密码至少 8 位，且不能全为同一字符")
    return v


def _strip_optional(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    return v or None


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    display_name: str
    department: str | None
    employee_no: str | None
    phone_ext: str | None
    role: str
    status: str
    created_at: datetime


class SettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    theme: Literal["light", "dark", "system"]
    language: str
    # portal 已下线：存量值由 0014 迁移为 chat，旧值不再允许反序列化或写入。
    default_landing_page: Literal["studio", "chat", "admin"]
    notification_config: dict


class SettingsPatch(BaseModel):
    theme: Literal["light", "dark", "system"] | None = None
    language: Literal["zh-CN", "en-US"] | None = None
    default_landing_page: Literal["studio", "chat", "admin"] | None = None
    # P3 W2：开放通知配置写入，服务端按类型白名单过滤（见 notification_service.sanitize_config）。
    notification_config: dict | None = None


class ProfilePatch(BaseModel):
    """用户自助修改本人资料；角色与状态只能由管理员改。"""

    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    department: str | None = Field(default=None, max_length=80)
    employee_no: str | None = Field(default=None, max_length=32)
    phone_ext: str | None = Field(default=None, max_length=20)

    @field_validator("display_name")
    @classmethod
    def _display_not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("显示名称不能只包含空格")
        return v

    _department_clean = field_validator("department")(_strip_optional)
    _employee_no_clean = field_validator("employee_no")(_strip_optional)
    _phone_ext_clean = field_validator("phone_ext")(_strip_optional)


class ChangePasswordRequest(BaseModel):
    """用户自助改密：需校验原密码，新密码走统一强度规则。"""

    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)

    _password_strong = field_validator("new_password")(_validate_password)


class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    display_name: str
    department: str | None
    employee_no: str | None
    phone_ext: str | None
    role: str
    status: str
    created_at: datetime
    workspace_name: str = ""


class AdminUserPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    department: str | None = Field(default=None, max_length=80)
    employee_no: str | None = Field(default=None, max_length=32)
    phone_ext: str | None = Field(default=None, max_length=20)
    role: Literal["admin", "member"] | None = None
    status: Literal["active", "disabled"] | None = None

    @field_validator("display_name")
    @classmethod
    def _display_not_blank(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("显示名称不能只包含空格")
        return v

    _department_clean = field_validator("department")(_strip_optional)
    _employee_no_clean = field_validator("employee_no")(_strip_optional)
    _phone_ext_clean = field_validator("phone_ext")(_strip_optional)


class AdminPasswordReset(BaseModel):
    password: str = Field(min_length=8, max_length=256)

    _password_strong = field_validator("password")(_validate_password)


class AdminUserCreate(BaseModel):
    """Admin creates an account directly; no invite code, no registration throttle."""

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    password: str | None = Field(default=None, max_length=256)  # 留空则由服务端自动生成
    role: Literal["admin", "member"] = "member"
    department: str | None = Field(default=None, max_length=80)
    employee_no: str | None = Field(default=None, max_length=32)
    phone_ext: str | None = Field(default=None, max_length=20)
    status: Literal["active", "disabled"] = "active"

    @field_validator("display_name")
    @classmethod
    def _display_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("显示名称不能只包含空格")
        return v

    @field_validator("password")
    @classmethod
    def _password_strong(cls, v: str | None) -> str | None:
        return None if v is None else _validate_password(v)

    _department_clean = field_validator("department")(_strip_optional)
    _employee_no_clean = field_validator("employee_no")(_strip_optional)
    _phone_ext_clean = field_validator("phone_ext")(_strip_optional)


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=8, max_length=256)
    employee_no: str | None = Field(default=None, max_length=32)
    invite_code: str | None = Field(default=None, max_length=64)
    security_question: str = Field(min_length=1, max_length=255)
    security_answer: str = Field(min_length=1, max_length=255)

    @field_validator("display_name", "security_question", "security_answer")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能只包含空格")
        return v

    _password_strong = field_validator("password")(_validate_password)
    _employee_no_clean = field_validator("employee_no")(_strip_optional)
    _invite_code_clean = field_validator("invite_code")(_strip_optional)


class ProfileOut(BaseModel):
    user: UserOut
    workspace_name: str


class StatsOverviewOut(BaseModel):
    assistants: int = 0
    knowledge_bases: int = 0
    documents: int = 0
    monthly_conversations: int = 0
    local_model_calls: int = 0


class TrendPointOut(BaseModel):
    """使用趋势单点：某天（本地日期）产生的消息数。"""

    date: str
    messages: int = 0
