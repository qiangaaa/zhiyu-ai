"""通用对话请求契约（P3 W3）。"""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.model_params import PARAM_FIELDS


class GeneralChatRequest(BaseModel):
    """通用对话：内容 + 所选模型 + 深度思考开关。

    参数固定为 GENERAL_CHAT_PARAMS，因此显式拒绝任何模型参数，
    避免"传了没生效"误导用户（与 reject_general_chat_params 同口径）。
    """

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=8000)
    # 本轮用户消息的附件 ID；发送前校验归属，消息落库时绑定。
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)
    # 手动阅读范围：附件 ID -> 选中的片段索引；与附件 ID 必须属于本轮附件。
    attachment_selection: dict[str, Annotated[list[int], Field(max_length=1000)]] = Field(default_factory=dict)
    # 继续读取下一批的附件 ID 列表；后端按历史消息已读片段决定下一批。
    attachment_continue: list[str] = Field(default_factory=list, max_length=5)
    model_id: str = Field(min_length=1, max_length=64)
    enable_thinking: bool = False

    @model_validator(mode="before")
    @classmethod
    def _reject_model_params(cls, data):
        """通用对话不接受模型参数，直接 422 而不是静默忽略。

        enable_thinking 是本请求的正式字段，不算"自定义参数"。
        """
        if isinstance(data, dict):
            offending = [
                field for field in PARAM_FIELDS
                if field in data and field not in cls.model_fields
            ]
            if offending:
                raise ValueError("通用对话不支持自定义模型参数，请创建工作室应用后调整")
        return data
