"""P2 应用与会话的请求/响应 Schema。"""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.model_params import ModelParams

# C3：编辑器只支持这三个白名单变量，避免死字段误导用户。
ALLOWED_VARIABLES = {"{用户输入}", "{知识库检索结果}", "{当前时间}"}


class AssistantCreate(BaseModel):
    """创建应用；参数覆盖写在 config.model_params 中。"""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    system_prompt: str = Field(default="", max_length=20000)
    variables: list[str] = Field(default_factory=list)
    model_id: str | None = None
    kb_ids: list[str] = Field(default_factory=list)
    config: dict = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        """应用名不能只有空白。"""
        v = v.strip()
        if not v:
            raise ValueError("应用名称不能只包含空格")
        return v

    @field_validator("variables")
    @classmethod
    def _validate_variables(cls, v: list[str]) -> list[str]:
        """只接受白名单变量，防止自定义变量造成模板注入。"""
        unknown = set(v) - ALLOWED_VARIABLES
        if unknown:
            raise ValueError(f"不支持的变量：{', '.join(sorted(unknown))}")
        return v

    @field_validator("config")
    @classmethod
    def _validate_params(cls, v: dict) -> dict:
        """提前校验 model_params，越界直接 422，不静默 clamp。"""
        params = v.get("model_params")
        if params is not None:
            ModelParams(**params)
        return v


class AssistantPatch(BaseModel):
    """修改应用；exclude_unset 保证只覆盖显式传入的字段。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    system_prompt: str | None = Field(default=None, max_length=20000)
    variables: list[str] | None = None
    model_id: str | None = None
    kb_ids: list[str] | None = None
    config: dict | None = None

    @field_validator("variables")
    @classmethod
    def _validate_variables(cls, v: list[str] | None) -> list[str] | None:
        """同创建时校验白名单变量。"""
        if v is None:
            return None
        unknown = set(v) - ALLOWED_VARIABLES
        if unknown:
            raise ValueError(f"不支持的变量：{', '.join(sorted(unknown))}")
        return v

    @field_validator("config")
    @classmethod
    def _validate_params(cls, v: dict | None) -> dict | None:
        """同创建时校验，避免存进库的参数越界。"""
        if v is None:
            return None
        params = v.get("model_params")
        if params is not None:
            ModelParams(**params)
        return v


class AssistantOut(BaseModel):
    """应用详情；params_source 由服务端计算，告诉用户参数来自哪一层。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    workspace_id: str
    owner_id: str
    name: str
    description: str | None
    system_prompt: str
    variables: list
    model_id: str | None
    status: str
    config: dict
    kb_ids: list[str] = Field(default_factory=list)
    params_source: str = "fallback"
    created_at: datetime
    updated_at: datetime


class SessionCreate(BaseModel):
    """开会话请求；当前只需为空对象，保留字段给二期 Agent。"""

    title: str | None = Field(default=None, max_length=100)


class SessionOut(BaseModel):
    """会话视图；summary 为当前生效摘要。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    assistant_id: str | None  # 应用删除后为空，历史仍可查看
    title: str
    summary: str | None
    summary_version: int
    message_count: int = 0
    last_active_at: datetime
    created_at: datetime


class SessionPatch(BaseModel):
    """会话改名。"""

    title: str = Field(min_length=1, max_length=100)


class MessageOut(BaseModel):
    """消息视图；引用单独嵌套返回。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    role: str
    content: str
    reasoning_content: str | None
    token_usage: dict | None
    is_compacted: bool
    params_snapshot: dict | None
    created_at: datetime
    references: list[dict] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """对话请求；本期只有 content，参数来自应用配置。"""

    content: str = Field(min_length=1, max_length=8000)
