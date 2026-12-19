"""P2 应用与会话的请求/响应 Schema。"""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.model_params import ModelParams
from app.schemas.attachment import ChatAttachmentOut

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
    pinned_at: datetime | None = None
    group_id: str | None = None
    created_at: datetime


class SessionPatch(BaseModel):
    """会话修改：title / pinned / group_id 至少传一个；兼容旧版只传 title。

    group_id 显式传 null 表示移回未分组；工作室会话只支持 title，由端点拦截。
    """

    title: str | None = Field(default=None, min_length=1, max_length=100)
    pinned: bool | None = None
    group_id: str | None = Field(default=None, min_length=1, max_length=36)

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, v: str | None) -> str | None:
        """标题去除首尾空白后不能为空，与旧版改名口径一致。"""
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("会话标题不能只包含空格")
        return v

    @model_validator(mode="after")
    def _validate_patch(self):
        """至少提供一个可修改字段；显式传 null 的 title/pinned 直接拒绝。"""
        if not self.model_fields_set:
            raise ValueError("至少需要提供一个可修改字段（title/pinned/group_id）")
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("会话标题不能为空")
        if "pinned" in self.model_fields_set and self.pinned is None:
            raise ValueError("pinned 不能为空")
        return self


class ConversationGroupCreate(BaseModel):
    """创建通用会话分组请求；名称去除首尾空白后 1–40 字。"""

    name: str = Field(min_length=1, max_length=40)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        """分组名不能只有空白。"""
        v = v.strip()
        if not v:
            raise ValueError("分组名称不能只包含空格")
        return v


class ConversationGroupOut(BaseModel):
    """分组视图；session_count 为该分组下当前用户的通用会话数。"""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    sort_order: int
    session_count: int = 0
    created_at: datetime
    updated_at: datetime


class SessionBatchRequest(BaseModel):
    """通用会话批量操作请求。

    ids 至少 1 条、最多 100 条；action=move 时必须显式提供 group_id
    （传 null 表示移到未分组）。ids 中的会话必须全部属于当前用户的通用会话。
    """

    ids: list[str] = Field(min_length=1, max_length=100)
    action: Literal["delete", "move", "pin", "unpin"]
    group_id: str | None = Field(default=None, min_length=1, max_length=36)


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
    attachments: list[ChatAttachmentOut] = Field(default_factory=list)
    # 本轮附件使用/未读/总数/模式（按附件 id），用于历史中的阅读进度和继续读取。
    attachment_context: dict | None = None


class ChatRequest(BaseModel):
    """对话/预览请求：content 为必填；enable_thinking 可选覆盖应用配置的深度思考开关。"""

    content: str = Field(min_length=1, max_length=8000)
    # 附件 ID 来自 POST /attachments；发送前校验归属，消息落库时绑定。
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)
    # 手动选中的片段索引与继续读取方向（工作室对话同样支持阅读范围）。
    attachment_selection: dict[str, Annotated[list[int], Field(max_length=1000)]] = Field(default_factory=dict)
    attachment_continue: list[str] = Field(default_factory=list, max_length=5)
    # None 表示沿用应用配置/模型默认；true/false 表示用户本次对话显式开关（仅工作室对话与预览使用）。
    enable_thinking: bool | None = None
