"""Part II: model parameter layering — hard limits, merging, upstream payload."""
import pytest
from pydantic import ValidationError

from app.core.model_params import (
    GENERAL_CHAT_PARAMS,
    THINKING_MIN_MAX_TOKENS,
    ModelParams,
    build_upstream_payload,
    general_chat_params,
    guess_supports_thinking,
    merge_studio_params,
    reject_general_chat_params,
    supports_thinking,
)
from app.core.responses import BizError


def test_hard_limits_reject_out_of_range():
    with pytest.raises(ValidationError):
        ModelParams(temperature=3.0)
    with pytest.raises(ValidationError):
        ModelParams(max_tokens=99999)
    with pytest.raises(ValidationError):
        ModelParams(top_p=1.5)


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        ModelParams(temperature=0.5, n=2)  # n 不在允许字段内


def test_stop_limits():
    with pytest.raises(ValidationError):
        ModelParams(stop=["a", "b", "c", "d", "e"])
    with pytest.raises(ValidationError):
        ModelParams(stop=["x" * 65])


def test_general_chat_is_fixed():
    p = general_chat_params()
    # 通用对话兜底输出上限提升到 8192，避免长代码/长文档在 2048 处被截断；
    # ModelParams 自身默认值仍保持 2048，供工作室模型默认层使用。
    assert p.temperature == 0.7 and p.max_tokens == 8192
    # 修改副本不得改变常量
    p.temperature = 0.1
    assert GENERAL_CHAT_PARAMS.temperature == 0.7


def test_merge_model_default_then_assistant_override():
    params, source = merge_studio_params({"temperature": 0.2, "max_tokens": 4096}, None)
    assert source == "model_default"
    assert params.temperature == 0.2 and params.max_tokens == 4096

    params, source = merge_studio_params({"temperature": 0.2, "max_tokens": 4096}, {"temperature": 1.0})
    assert source == "assistant"
    assert params.temperature == 1.0
    assert params.max_tokens == 4096  # 继承自模型默认值


def test_merge_fallback_when_empty():
    params, source = merge_studio_params(None, None)
    assert source == "fallback"
    assert params.temperature == 0.7


def test_merge_rejects_bad_override():
    with pytest.raises(ValidationError):
        merge_studio_params(None, {"temperature": 9})


def test_general_chat_rejects_params():
    with pytest.raises(BizError) as exc:
        reject_general_chat_params({"messages": [], "temperature": 0.3})
    assert exc.value.status_code == 422
    # 无参数时不报错
    reject_general_chat_params({"messages": []})


def test_build_upstream_payload_is_explicit():
    params = ModelParams(temperature=0.2, seed=42, stop=["END"], enable_thinking=True)
    payload = build_upstream_payload("qwen", [{"role": "user", "content": "hi"}], params)
    assert payload["temperature"] == 0.2
    assert payload["seed"] == 42
    assert payload["stop"] == ["END"]
    assert payload["chat_template_kwargs"] == {"enable_thinking": True}
    assert payload["stream"] is True
    # 不得泄漏多余字段
    assert set(payload) <= {
        "model", "messages", "temperature", "top_p", "max_tokens",
        "presence_penalty", "frequency_penalty", "stream", "stop", "seed",
        "chat_template_kwargs", "stream_options",
    }


def test_qwen4_thinking_detection_and_explicit_false():
    """qwen4 默认支持思考；关闭开关时仍下发 enable_thinking=False。"""
    assert guess_supports_thinking("qwen4-35b-a3b") is True
    assert guess_supports_thinking("qwen3-reasoner") is True
    assert guess_supports_thinking("plain-chat") is False
    assert THINKING_MIN_MAX_TOKENS >= 8192

    off = ModelParams(enable_thinking=False)
    payload = build_upstream_payload(
        "qwen4-35b-a3b", [{"role": "user", "content": "hi"}], off,
        thinking_capable=True,
    )
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}

    on = ModelParams(enable_thinking=True)
    payload_on = build_upstream_payload(
        "qwen4-35b-a3b", [{"role": "user", "content": "hi"}], on,
        thinking_capable=True,
    )
    assert payload_on["chat_template_kwargs"] == {"enable_thinking": True}

    plain = build_upstream_payload(
        "plain-chat", [{"role": "user", "content": "hi"}], off,
    )
    assert "chat_template_kwargs" not in plain


def test_legacy_false_thinking_metadata_can_be_repaired():
    """旧库 qwen4 自动猜测为 false 时，名称规则自动修正；人工关闭优先。"""
    legacy = {"supports_thinking": False}
    assert supports_thinking(legacy, "qwen4-35b-a3b") is True
    assert supports_thinking({"supports_thinking": False, "supports_thinking_manual": True}, "qwen4-35b-a3b") is False
    assert supports_thinking({"supports_thinking": True}, "plain-chat") is True
