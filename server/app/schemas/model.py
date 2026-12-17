from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["LLM", "TEXT_EMBEDDING", "RERANK", "SPEECH2TEXT", "TTS"]


class ProviderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    base_url: str
    enabled: bool
    created_at: datetime


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str | None = Field(default=None, max_length=1024)
    # B6：删除 provider_type——从未落库，也不影响任何行为。

    @field_validator("name", "base_url")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能为空")
        return v


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=1024)
    enabled: bool | None = None


class ModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider_id: str
    model_name: str
    capability: str
    display_name: str
    enabled: bool
    params: dict
    # P3：由 params.supports_thinking 派生，供通用对话渲染深度思考开关。
    supports_thinking: bool = False
    # 是否支持视觉图片输入；前端用于提示当前模型能否直接读取图片。
    supports_vision: bool = False


class ModelCreate(BaseModel):
    provider_id: str = Field(min_length=1)
    model_name: str = Field(min_length=1, max_length=160)
    capability: Capability = "LLM"
    display_name: str | None = Field(default=None, max_length=160)
    enabled: bool = True

    @field_validator("model_name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("模型名不能为空")
        return v


class ModelPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=160)
    enabled: bool | None = None
    capability: Capability | None = None  # B5：允许人工纠正 discover 的猜测
    params: dict | None = None  # P2：管理员配置模型默认参数，作为工作室参数分层的下层
    # P3：管理员纠正"是否支持深度思考"；存放在 models.params.supports_thinking。
    supports_thinking: bool | None = None

    @field_validator("params")
    @classmethod
    def _validate_params(cls, v: dict | None) -> dict | None:
        """模型默认参数也必须过 ModelParams 校验，防止越界值存进库。

        元数据键（如 supports_thinking）不参与工作室参数校验，先剥离再校验。
        """
        if v is None:
            return None
        from app.core.model_params import ModelParams, split_model_meta

        studio, _meta = split_model_meta(v)
        ModelParams(**studio)
        return v


class DiscoverRequest(BaseModel):
    provider_id: str = Field(min_length=1)
