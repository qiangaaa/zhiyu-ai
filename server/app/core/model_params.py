"""模型参数分层（P2 契约提前落地）：硬上限、通用对话固定值、三层合并。"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["LLM", "TEXT_EMBEDDING", "RERANK", "SPEECH2TEXT", "TTS"]

# 参与「通用对话拒绝模型参数」检查的字段清单。
PARAM_FIELDS = (
    "temperature", "top_p", "max_tokens", "presence_penalty",
    "frequency_penalty", "stop", "seed", "enable_thinking",
)


class ModelParams(BaseModel):
    """工作室可调参数集；extra='forbid' 阻断未知字段。"""

    model_config = ConfigDict(extra="forbid")

    temperature: float = Field(default=0.7, ge=0.0, le=1.5)
    top_p: float = Field(default=0.9, ge=0.05, le=1.0)
    # 上限从 8192 提到 32768：65k 窗口的一半留作输出，另一半留给输入；
    # 输入侧另有 context_budget 预算裁剪兜底，避免长对话把两者叠加撑爆窗口。
    max_tokens: int = Field(default=2048, ge=64, le=32768)
    presence_penalty: float = Field(default=0.0, ge=-2.0, le=2.0)
    frequency_penalty: float = Field(default=0.0, ge=-2.0, le=2.0)
    stop: list[str] = Field(default_factory=list, max_length=4)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    enable_thinking: bool = False

    @field_validator("stop")
    @classmethod
    def _check_stop(cls, v: list[str]) -> list[str]:
        """校验 stop 列表条数与单条长度。"""
        if len(v) > 4:
            raise ValueError("stop 最多 4 条")
        for item in v:
            if len(item) > 64:
                raise ValueError("每条 stop 不能超过 64 个字符")
        return v


# 通用对话参数写死在代码中（非配置项），避免被误改。
# 输出上限从 2048 提高到 8192：长代码/长文档回答常在 2048 处被上游按
# finish_reason=length 截断；模型默认层显式配置的 max_tokens 仍优先使用，
# 历史输入预算由 context_budget 按输出上限自动收紧。
GENERAL_CHAT_PARAMS = ModelParams(
    temperature=0.7, top_p=0.9, max_tokens=8192,
    presence_penalty=0.0, frequency_penalty=0.0,
    stop=[], seed=None, enable_thinking=False,
)

# models.params 里除工作室参数外的元数据键。
# ModelParams 是 extra='forbid'，所以元数据必须在进入参数合并前剥离，
# 否则带 supports_thinking 的模型会在工作室对话时报 500。
MODEL_META_KEYS = ("supports_thinking", "supports_thinking_manual", "supports_vision")

# 按模型名猜测是否支持深度思考；管理员可在模型编辑页纠正。
THINKING_NAME_HINTS = (
    "qwen3", "qwen4", "qwq", "deepseek-r1", "r1-", "k3", "reasoner", "thinking",
)

# 思考过程与最终回答共用 max_tokens；通用对话开启思考时至少给到该预算，
# 避免 Qwen4 等长思考模型耗尽 2048 后没有最终回答（表现为“思考后空白”）。
THINKING_MIN_MAX_TOKENS = 16384


def guess_supports_thinking(model_name: str) -> bool:
    """按模型名启发式判断是否支持深度思考（仅用于建模型时的初值）。"""
    name = (model_name or "").lower()
    return any(hint in name for hint in THINKING_NAME_HINTS)


def guess_supports_vision(model_name: str) -> bool:
    """按模型名启发式判断是否能接收 OpenAI 兼容的多模态图片输入。

    仅用于对话附件提示与是否发送 image_url；文本模型不会收到图片二进制。
    """
    name = (model_name or "").lower()
    return any(hint in name for hint in (
        "vision", "-vl", "vl-", "/vl", "-omni", "/omni", "gpt-4o", "gpt-4.1", "gpt-5", "gemini",
    ))


def supports_vision(params: dict[str, Any] | None, model_name: str | None = None) -> bool:
    """读取模型视觉能力：管理员显式配置优先，否则按模型名启发式判断。"""
    _studio, meta = split_model_meta(params)
    if meta.get("supports_vision") is not None:
        return meta.get("supports_vision") is True
    return bool(model_name and guess_supports_vision(model_name))


def split_model_meta(params: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """把 models.params 拆成（工作室参数, 元数据），元数据不进 ModelParams。"""
    if not params:
        return {}, {}
    meta = {k: v for k, v in params.items() if k in MODEL_META_KEYS}
    studio = {k: v for k, v in params.items() if k not in MODEL_META_KEYS}
    return studio, meta


def supports_thinking(params: dict[str, Any] | None, model_name: str | None = None) -> bool:
    """读取模型是否支持深度思考。

    历史模型参数里可能存了旧的自动猜测结果（例如 qwen4-35b-a3b 被存为
    false）。管理员手工纠正后写 supports_thinking_manual=True；未手工纠正
    时用当前名称规则重新判断，避免旧库必须手工改一遍。
    """
    _studio, meta = split_model_meta(params)
    if meta.get("supports_thinking_manual") is True:
        return meta.get("supports_thinking") is True
    if meta.get("supports_thinking") is True:
        return True
    if model_name:
        return guess_supports_thinking(model_name)
    return False

ParamSource = Literal["assistant", "model_default", "fallback"]


def merge_studio_params(
    model_default: dict[str, Any] | None,
    assistant_override: dict[str, Any] | None,
) -> tuple[ModelParams, ParamSource]:
    """Merge model default then assistant override, validating each layer.

    Returns the effective params and where they came from, so the editor can
    show "current params come from X" and users don't mistake a model default
    for their own setting.
    """
    merged: dict[str, Any] = {}
    source: ParamSource = "fallback"
    # exclude_unset：每一层只能覆盖自己显式设置的字段，
    # 否则 pydantic 的默认值会冲掉下层配置（例如模型默认的
    # max_tokens=4096 会被只改 temperature 的应用覆盖重置为 2048）。
    # 下层的默认值由最终构造补全。
    if model_default:
        studio_default, _meta = split_model_meta(model_default)
        if studio_default:
            merged.update(ModelParams(**studio_default).model_dump(exclude_unset=True))
            source = "model_default"
    if assistant_override:
        merged.update(ModelParams(**assistant_override).model_dump(exclude_unset=True))
        source = "assistant"
    return ModelParams(**merged), source


def general_chat_params() -> ModelParams:
    return GENERAL_CHAT_PARAMS.model_copy(deep=True)


def general_chat_params_for_model(model: Any | None) -> ModelParams:
    """通用对话实际参数：模型默认层 + 通用兜底（P3 R1）。

    固定 GENERAL_CHAT_PARAMS 会让参数敏感模型（如 Kimi 只接受
    temperature=1）100% 收到上游 400。这里改为读取 `models.params`
    工作室参数层，未显式设置的字段仍由通用兜底值补齐。
    调用方需另把 enable_thinking 按用户开关覆盖。
    """
    model_params = getattr(model, "params", None) if model is not None else None
    studio_default, _meta = split_model_meta(model_params)
    if studio_default:
        # 复用分层合并：只取模型显式设置的字段，其余走 ModelParams 默认值
        # （与 GENERAL_CHAT_PARAMS 同值），元数据键已在 split 阶段剥离。
        params, _source = merge_studio_params(studio_default, None)
        return params
    return general_chat_params()


def reject_general_chat_params(body: dict[str, Any]) -> None:
    """Explicitly reject model params on general chat (ignore would mislead users)."""
    from app.core.responses import BizError

    offending = [f for f in PARAM_FIELDS if f in body]
    if offending:
        raise BizError(
            422,
            "通用对话不支持自定义模型参数，请创建工作室应用后调整",
        )


def build_upstream_payload(
    model_name: str,
    messages: list[dict[str, Any]],
    params: ModelParams,
    stream: bool = True,
    thinking_capable: bool | None = None,
) -> dict[str, Any]:
    """显式构造上游请求体，禁止 **params 透传造成字段泄漏。"""
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "temperature": params.temperature,
        "top_p": params.top_p,
        "max_tokens": params.max_tokens,
        "presence_penalty": params.presence_penalty,
        "frequency_penalty": params.frequency_penalty,
        "stream": stream,
    }
    if params.stop:
        payload["stop"] = params.stop
    if params.seed is not None:
        payload["seed"] = params.seed
    if thinking_capable is None:
        thinking_capable = guess_supports_thinking(model_name)
    # 支持思考的模型：无论开关是 true 还是 false 都显式下发。
    # 只在 true 时下发会让 Qwen 默认进入思考模式，关闭开关仍然输出思考过程。
    if params.enable_thinking or thinking_capable:
        payload["chat_template_kwargs"] = {"enable_thinking": bool(params.enable_thinking)}
    if stream:
        # C2：OpenAI 兼容端默认流式不返回 usage，显式开启供 P3 统计使用；
        # 个别不兼容的供应商可通过 CHAT_STREAM_USAGE=false 关闭。
        from app.core.config import settings

        if settings.chat_stream_usage:
            payload["stream_options"] = {"include_usage": True}
    return payload
