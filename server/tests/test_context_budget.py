"""上下文 token 预算：估算、历史裁剪、提高 max_tokens 后不撑爆 65k 窗口。"""
import math
from app.core.context_budget import (
    CONTEXT_WINDOW_TOKENS,
    SAFETY_MARGIN_TOKENS,
    estimate_tokens,
    fit_history_by_budget,
)
from app.core.model_params import ModelParams


def test_estimate_tokens_is_conservative_and_empty_safe():
    assert estimate_tokens("") == 0
    assert estimate_tokens(None) == 0
    # 中文按 1.5 字符/token，英文按 4 字符/token，均向上取整。
    assert estimate_tokens("中" * 30) == 20
    assert estimate_tokens("a" * 40) == 10
    assert estimate_tokens("中文 mixed") > 0


def test_max_tokens_upper_raised_to_32768():
    assert ModelParams(max_tokens=32768).max_tokens == 32768
    assert ModelParams().max_tokens == 2048  # 默认值不变
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ModelParams(max_tokens=32769)


def test_fit_history_keeps_recent_and_drops_old():
    history = [
        {"role": "user", "content": f"old{i}", "tokens": 1000} for i in range(6)
    ]
    # 人为用极小 window 强制只留最近 3 条：
    # 预算 = 5000 - 0 - 1000 - 1000 = 3000，每条 1000 → 留 3 条。
    kept = fit_history_by_budget(
        history, fixed_tokens=1000, max_tokens=1000, window=5000, margin=0,
    )
    assert [h["content"] for h in kept] == ["old3", "old4", "old5"]  # 正序、最近的


def test_higher_max_tokens_shrinks_history_budget():
    """输出上限越高，可保留的历史越少——这是提高上限不撑爆窗口的关键。"""
    history = [{"role": "user", "content": f"m{i}", "tokens": 4000} for i in range(12)]
    low = fit_history_by_budget(history, fixed_tokens=2000, max_tokens=2048)
    high = fit_history_by_budget(history, fixed_tokens=2000, max_tokens=32768)
    assert len(high) < len(low)

    # 两种情况下：输入 + 输出 + 余量均不超过窗口。
    for kept, out in ((low, 2048), (high, 32768)):
        inp = 2000 + sum(h["tokens"] for h in kept)
        assert inp + out + SAFETY_MARGIN_TOKENS <= CONTEXT_WINDOW_TOKENS


def test_no_room_returns_empty_history():
    # 固定部分 + 输出已超过窗口：历史全部丢弃，不能负数预算导致逻辑错乱。
    assert fit_history_by_budget(
        [{"role": "user", "content": "x", "tokens": 100}],
        fixed_tokens=70000, max_tokens=32768,
    ) == []


def test_build_messages_applies_budget(monkeypatch):
    """端到端：_build_messages 在 max_tokens 很大时自动裁剪历史。"""
    from app.services import chat_service
    from app.services.chat_service import _build_messages

    monkeypatch.setattr(chat_service, "retrieval_service", _FakeRetrieval())
    from datetime import UTC, datetime

    assistant = _FakeAssistant()
    conversation = _FakeConversation()
    conversation.summary = None

    def fake_execute(_stmt):
        # 每条 12000 中文字符 ≈ 8000 tokens；8 条 ≈ 64000 tokens，
        # 低输出预算能留大部分，高输出预算（32768）只能留少量，差异明显。
        msgs = [
            _FakeMessage(role="user", content="史" * 12000, created_at=datetime.now(UTC).replace(tzinfo=None))
            for _ in range(8)
        ]
        return _FakeResult(msgs)

    db = _FakeDb(fake_execute)
    few = _build_messages(db, assistant, conversation, "问题", refs=[], max_tokens=2048)
    many = _build_messages(db, assistant, conversation, "问题", refs=[], max_tokens=32768)
    # 输出预算大时，保留的历史消息条数应更少。
    assert len(many) < len(few)


def test_build_messages_keeps_chronological_order(monkeypatch):
    """P0 回归：DB 的 DESC 历史须转成 user/assistant 交替的正序。"""
    from datetime import UTC, datetime

    from app.services import chat_service
    from app.services.chat_service import _build_messages

    monkeypatch.setattr(chat_service, "retrieval_service", _FakeRetrieval())
    now = datetime.now(UTC).replace(tzinfo=None)
    # DB 顺序：最新在前（A2 → U2 → A1 → U1）
    desc = [
        _FakeMessage(role="assistant", content="答2", created_at=now),
        _FakeMessage(role="user", content="问2", created_at=now),
        _FakeMessage(role="assistant", content="答1", created_at=now),
        _FakeMessage(role="user", content="问1", created_at=now),
    ]
    messages = _build_messages(
        _FakeDb(lambda _stmt: _FakeResult(desc)), _FakeAssistant(),
        _FakeConversation(), "本轮问题", refs=[],
    )
    # system + 正序历史 + 本轮提问
    dialog = [m for m in messages if m["role"] in {"user", "assistant"}]
    assert [m["role"] for m in dialog] == [
        "user", "assistant", "user", "assistant", "user",
    ]
    assert [m["content"] for m in dialog[:-1]] == ["问1", "答1", "问2", "答2"]


def test_build_messages_keeps_newest_when_budget_tight(monkeypatch):
    """P0 回归：预算只够两条时保留最新的两条，而不是最旧的两条。"""
    from datetime import UTC, datetime

    from app.services import chat_service
    from app.services.chat_service import _build_messages

    monkeypatch.setattr(chat_service, "retrieval_service", _FakeRetrieval())
    now = datetime.now(UTC).replace(tzinfo=None)
    # 4 条 DESC 历史，每条 22500 字 ≈ 15000 tokens；max_tokens=32768 时
    # 预算约 65536-2048-32768-固定 ≈ 3 万 token → 恰好只够最新 2 条。
    desc = [
        _FakeMessage(role="assistant", content="新答" + "史" * 22500, created_at=now),
        _FakeMessage(role="user", content="新问" + "史" * 22500, created_at=now),
        _FakeMessage(role="assistant", content="旧答" + "史" * 22500, created_at=now),
        _FakeMessage(role="user", content="旧问" + "史" * 22500, created_at=now),
    ]
    messages = _build_messages(
        _FakeDb(lambda _stmt: _FakeResult(desc)), _FakeAssistant(),
        _FakeConversation(), "本轮问题", refs=[], max_tokens=32768,
    )
    kept = [m["content"] for m in messages if m["content"].startswith(("新", "旧"))]
    # 无论保留几条，出现的必须是「新」系列，绝不能是「旧」；且顺序正序（新问在答前）。
    assert kept and all(c.startswith("新") for c in kept)
    assert kept[0].startswith("新问")


def test_build_messages_logs_when_trimming(monkeypatch, caplog):
    """LT-02：历史被裁剪时留下可观测日志，便于排查「模型忘了前文」。"""
    import logging
    from datetime import UTC, datetime

    from app.services import chat_service
    from app.services.chat_service import _build_messages

    monkeypatch.setattr(chat_service, "retrieval_service", _FakeRetrieval())
    items = [
        _FakeMessage(role="user", content="史" * 12000, created_at=datetime.now(UTC).replace(tzinfo=None))
        for _ in range(8)
    ]
    db = _FakeDb(lambda _stmt: _FakeResult(items))
    with caplog.at_level(logging.INFO, logger="zhiyu.chat"):
        _build_messages(db, _FakeAssistant(), _FakeConversation(), "问题", refs=[], max_tokens=32768)
    assert "上下文预算裁剪" in caplog.text


# --- 测试替身 ---

class _FakeRetrieval:
    def render_system_prompt(self, system_prompt, user_input, retrieved, now):
        return system_prompt or "sys"


class _FakeAssistant:
    system_prompt = "你是助手"


class _FakeConversation:
    id = "conv-budget"
    summary = None


class _FakeMessage:
    def __init__(self, role, content, created_at):
        self.role = role
        self.content = content
        self.created_at = created_at


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeDb:
    def __init__(self, execute_fn):
        self._execute_fn = execute_fn

    def execute(self, stmt):
        return self._execute_fn(stmt)


def test_estimate_tokens_emoji_is_conservative():
    """N2：emoji/假名按 1 字符/token 高估，不能低估导致裁剪偏晚。"""
    assert estimate_tokens("😀" * 100) == 100
    assert estimate_tokens("あ" * 50) == 50
    # 中英混合仍按各自规则，不互相干扰。
    assert estimate_tokens("中文😀abc") == math.ceil(2 / 1.5 + 1 + 3 / 4)


def test_build_general_messages_keeps_chronological_order():
    """N1：通用会话上下文必须是 user/assistant 交替的正序（与 P0 同口径）。"""
    from datetime import UTC, datetime

    from app.services.chat_service import _build_general_messages

    now = datetime.now(UTC).replace(tzinfo=None)
    desc = [
        _FakeMessage(role="assistant", content="答2", created_at=now),
        _FakeMessage(role="user", content="问2", created_at=now),
        _FakeMessage(role="assistant", content="答1", created_at=now),
        _FakeMessage(role="user", content="问1", created_at=now),
    ]
    conversation = _FakeConversation()
    conversation.summary = "旧摘要"
    messages = _build_general_messages(
        _FakeDb(lambda _stmt: _FakeResult(desc)), conversation, "本轮问题",
    )
    dialog = [m for m in messages if m["role"] in {"user", "assistant"}]
    assert [m["role"] for m in dialog] == [
        "user", "assistant", "user", "assistant", "user",
    ]
    assert [m["content"] for m in dialog[:-1]] == ["问1", "答1", "问2", "答2"]


def test_build_general_messages_keeps_newest_when_budget_tight():
    """N1：通用会话预算不足时保留最新两条，不能留最旧。"""
    from datetime import UTC, datetime

    from app.services.chat_service import _build_general_messages

    now = datetime.now(UTC).replace(tzinfo=None)
    desc = [
        _FakeMessage(role="assistant", content="新答" + "史" * 22500, created_at=now),
        _FakeMessage(role="user", content="新问" + "史" * 22500, created_at=now),
        _FakeMessage(role="assistant", content="旧答" + "史" * 22500, created_at=now),
        _FakeMessage(role="user", content="旧问" + "史" * 22500, created_at=now),
    ]
    messages = _build_general_messages(
        _FakeDb(lambda _stmt: _FakeResult(desc)), _FakeConversation(), "本轮问题",
        max_tokens=32768,
    )
    kept = [m["content"] for m in messages if m["content"].startswith(("新", "旧"))]
    assert kept and all(c.startswith("新") for c in kept)
    assert kept[0].startswith("新问")
