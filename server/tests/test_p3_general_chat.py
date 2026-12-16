"""P3 W3：通用对话后端（会话、SSE、模型切换、深度思考、隔离）。"""
import pytest
from sqlalchemy import select

from app.core.database import get_db
from app.core.model_params import GENERAL_CHAT_PARAMS
from app.models import Conversation, Message, Model

GENERAL = "/api/v1/general"


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _db(client):
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


@pytest.fixture
def general_env(client, seeded_admin):
    """建供应商与两个 LLM 模型（一个支持深度思考、一个不支持）。"""
    h = _login(client, "admin", seeded_admin["password"])
    provider_id = client.post("/api/v1/model-providers", json={
        "name": "通用对话供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    plain = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "plain-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    thinker = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "qwen3-reasoner", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    embed = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "bge-embed", "capability": "TEXT_EMBEDDING",
    }, headers=h).json()["data"]["id"]
    return {"h": h, "provider_id": provider_id, "plain": plain, "thinker": thinker, "embed": embed}


def _new_session(client, h, title=None):
    body = {"title": title} if title else {}
    r = client.post(f"{GENERAL}/sessions", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def _sse(client, h, sid, model_id, content="你好", thinking=False):
    with client.stream(
        "POST", f"{GENERAL}/sessions/{sid}/chat",
        json={"content": content, "model_id": model_id, "enable_thinking": thinking},
        headers=h,
    ) as resp:
        return resp.status_code, resp.read().decode("utf-8")


def _fake_stream(captured: list):
    async def fake(base_url, api_key, payload):
        captured.append(payload)
        yield {"type": "delta", "content": "通用"}
        yield {"type": "delta", "content": "回答"}
        yield {"type": "usage", "usage": {"prompt": 5, "completion": 2}}

    return fake


def test_create_and_list_general_sessions(client, general_env):
    """通用会话 assistant_id 为空；列表只含自己的通用会话。"""
    h = general_env["h"]
    sid = _new_session(client, h, "写作助手")
    created = client.get(f"{GENERAL}/sessions", headers=h).json()["data"]
    assert len(created) == 1
    assert created[0]["id"] == sid
    assert created[0]["assistant_id"] is None
    assert created[0]["title"] == "写作助手"
    assert created[0]["message_count"] == 0


def test_general_chat_streams_and_persists(client, general_env, monkeypatch):
    """无应用也能提问：流式输出、落库、刷新后历史仍在。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    captured: list = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    status, body = _sse(client, h, sid, general_env["plain"], content="介绍一下你自己")
    assert status == 200
    assert "event: delta" in body and "通用" in body
    assert "event: done" in body
    # 通用对话不产生引用。
    assert "event: reference" not in body

    messages = client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "介绍一下你自己"
    assert messages[1]["content"] == "通用回答"
    assert messages[1]["references"] == []
    assert messages[1]["token_usage"] == {"prompt": 5, "completion": 2}

    # 首条消息自动生成标题。
    session = client.get(f"{GENERAL}/sessions", headers=h).json()["data"][0]
    assert session["title"] == "介绍一下你自己"
    assert session["message_count"] == 2

    # 上游参数固定为通用对话常量，且不带知识库提示词。
    payload = captured[0]
    assert payload["temperature"] == 0.7 and payload["max_tokens"] == GENERAL_CHAT_PARAMS.max_tokens
    assert payload["model"] == "plain-chat"
    assert all(m["role"] in {"user", "assistant", "system"} for m in payload["messages"])
    assert any(
        m["role"] == "system" and "默认使用简体中文回答" in m["content"]
        for m in payload["messages"]
    )
    assert not any("知识库" in m["content"] for m in payload["messages"])
    assert "chat_template_kwargs" not in payload


def test_general_chat_can_switch_models(client, general_env, monkeypatch):
    """模型列表里所有已启用的 LLM 模型都可切换。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    captured: list = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    assert _sse(client, h, sid, general_env["plain"])[0] == 200
    assert _sse(client, h, sid, general_env["thinker"])[0] == 200
    assert [p["model"] for p in captured] == ["plain-chat", "qwen3-reasoner"]


def test_general_chat_rejects_unusable_models(client, general_env):
    """不存在、非 LLM、已停用的模型一律 400，且在流开始前返回。"""
    h = general_env["h"]
    sid = _new_session(client, h)

    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": "不存在的模型ID",
    }, headers=h)
    assert r.status_code == 400 and "模型不存在" in r.json()["message"]

    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["embed"],
    }, headers=h)
    assert r.status_code == 400 and "对话模型" in r.json()["message"]

    client.patch(f"/api/v1/models/{general_env['plain']}", json={"enabled": False}, headers=h)
    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"],
    }, headers=h)
    assert r.status_code == 400 and "停用" in r.json()["message"]
    # 失败的请求不留任何消息。
    assert client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"] == []


def test_thinking_supported_model_passes_flag(client, general_env, monkeypatch):
    """支持深度思考的模型：开关生效，下发 chat_template_kwargs。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    captured: list = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    status, body = _sse(client, h, sid, general_env["thinker"], thinking=True)
    assert status == 200 and "event: done" in body
    assert captured[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert captured[0]["max_tokens"] >= 16384
    # 开关关闭时也必须显式下发 False，否则 Qwen 会默认思考。
    _sse(client, h, sid, general_env["thinker"], thinking=False)
    assert captured[1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert captured[1]["max_tokens"] == GENERAL_CHAT_PARAMS.max_tokens


def test_thinking_unsupported_model_returns_400(client, general_env):
    """模型不支持深度思考：明确 400 中文报错，不静默忽略。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"], "enable_thinking": True,
    }, headers=h)
    assert r.status_code == 400
    assert r.json()["message"] == "当前模型不支持深度思考"
    # 不支持时也不产生消息。
    assert client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"] == []


def test_supports_thinking_flag_lifecycle(client, general_env):
    """建模型按名称猜测；管理员可纠正；列表里能读到。"""
    h = general_env["h"]
    models = {m["id"]: m for m in client.get("/api/v1/models?capability=LLM", headers=h).json()["data"]}
    assert models[general_env["plain"]]["supports_thinking"] is False
    assert models[general_env["thinker"]]["supports_thinking"] is True

    patched = client.patch(f"/api/v1/models/{general_env['plain']}", json={
        "supports_thinking": True,
    }, headers=h)
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["supports_thinking"] is True

    # 只改工作室参数时不得丢掉元数据。
    kept = client.patch(f"/api/v1/models/{general_env['plain']}", json={
        "params": {"temperature": 1.0},
    }, headers=h)
    assert kept.status_code == 200, kept.text
    assert kept.json()["data"]["supports_thinking"] is True
    assert kept.json()["data"]["params"]["temperature"] == 1.0

    # 带元数据的 params 仍然通过校验（不会因 extra='forbid' 报 500）。
    db = _db(client)
    try:
        model = db.get(Model, general_env["plain"])
        assert model.params["supports_thinking"] is True
    finally:
        db.close()


def test_qwen4_thinking_auto_repair_and_manual_override(client, general_env):
    """qwen4 名称自动识别；旧库 false 无人工标记可自动修正；人工关闭后保持关闭。"""
    h = general_env["h"]
    created = client.post("/api/v1/models", json={
        "provider_id": general_env["provider_id"],
        "model_name": "qwen4-35b-a3b",
        "capability": "LLM",
    }, headers=h)
    assert created.status_code == 200, created.text
    qid = created.json()["data"]["id"]
    assert created.json()["data"]["supports_thinking"] is True

    # 模拟旧版本按旧规则存进库的 false（无 supports_thinking_manual）。
    db = _db(client)
    try:
        model = db.get(Model, qid)
        model.params = {"supports_thinking": False}
        db.commit()
    finally:
        db.close()
    listed = {
        m["id"]: m for m in client.get("/api/v1/models?capability=LLM", headers=h).json()["data"]
    }
    assert listed[qid]["supports_thinking"] is True

    # 管理员显式关闭后，不再被名称规则自动改回。
    patched = client.patch(f"/api/v1/models/{qid}", json={"supports_thinking": False}, headers=h)
    assert patched.status_code == 200
    assert patched.json()["data"]["supports_thinking"] is False
    listed = {
        m["id"]: m for m in client.get("/api/v1/models?capability=LLM", headers=h).json()["data"]
    }
    assert listed[qid]["supports_thinking"] is False


def test_reasoning_only_length_persists_fallback(client, general_env, monkeypatch):
    """思考耗尽输出预算时不能空白：保留思考过程并落兜底说明。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    captured: list = []

    async def fake(base_url, api_key, payload):
        captured.append(payload)
        yield {"type": "reasoning", "content": "长思考片段"}
        yield {"type": "finish", "reason": "length"}
        yield {"type": "usage", "usage": {"prompt": 5, "completion": 2048}}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    status, body = _sse(client, h, sid, general_env["thinker"], thinking=True)
    assert status == 200
    assert "长思考片段" in body
    assert "未生成最终回答" in body
    assert "event: done" in body
    messages = client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"]
    assert messages[-1]["role"] == "assistant"
    assert "未生成最终回答" in messages[-1]["content"]
    assert messages[-1]["reasoning_content"] == "长思考片段"


def test_content_length_adds_truncation_notice_and_closes_code_fence(
    client, general_env, monkeypatch,
):
    """正文到达 max_tokens：保留原文但追加可见提示；未闭合代码块自动收尾。"""
    h = general_env["h"]
    sid = _new_session(client, h)

    async def fake(base_url, api_key, payload):
        yield {"type": "delta", "content": "```python\nprint('长代码'"}
        yield {"type": "finish", "reason": "length"}
        yield {"type": "usage", "usage": {"prompt": 5, "completion": 8192}}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    status, body = _sse(client, h, sid, general_env["plain"], content="写一段长代码")
    assert status == 200
    assert "event: done" in body
    assert "输出长度上限" in body
    messages = client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"]
    content = messages[-1]["content"]
    # 代码围栏被补齐，提示不会随未闭合围栏落进代码块里。
    assert content.count("```") == 2
    assert content.rstrip().endswith("输出。）")


def test_thinking_off_suppresses_reasoning_content(client, general_env, monkeypatch):
    """关闭深度思考时，即使上游返回 reasoning 也不展示、不落库思考内容。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    captured: list = []

    async def fake(base_url, api_key, payload):
        captured.append(payload)
        yield {"type": "reasoning", "content": "不应显示的思考"}
        yield {"type": "delta", "content": "最终回答"}
        yield {"type": "usage", "usage": {"prompt": 5, "completion": 2}}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    status, body = _sse(client, h, sid, general_env["thinker"], thinking=False)
    assert status == 200
    assert "event: reasoning" not in body
    assert "最终回答" in body
    assert captured[0]["chat_template_kwargs"] == {"enable_thinking": False}
    messages = client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"]
    assert messages[-1]["content"] == "最终回答"
    assert messages[-1]["reasoning_content"] is None


def test_studio_params_still_work_with_meta_key(client, general_env, monkeypatch):
    """models.params 带 supports_thinking 时，工作室对话不受影响。"""
    h = general_env["h"]
    patched = client.patch(f"/api/v1/models/{general_env['plain']}", json={
        "params": {"temperature": 1.0, "supports_thinking": True},
    }, headers=h)
    assert patched.status_code == 200, patched.text

    aid = client.post("/api/v1/assistants", json={
        "name": "元数据应用", "model_id": general_env["plain"], "system_prompt": "你是助手",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    captured: list = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.sessions._run_compact", lambda *_a, **_k: None)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "问题"}, headers=h) as resp:
        body = resp.read().decode("utf-8")
    assert "event: done" in body
    assert captured[0]["temperature"] == 1.0  # 来自模型默认参数


def test_general_chat_rejects_model_params(client, general_env):
    """通用对话请求体带模型参数直接 422，不静默忽略。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"], "temperature": 0.2,
    }, headers=h)
    assert r.status_code == 422
    assert "通用对话不支持自定义模型参数" in r.text


def test_sessions_do_not_cross_between_general_and_studio(client, general_env, monkeypatch):
    """工作室 session_id 调 /general/* 一律 404；通用 session 调工作室对话也 404。"""
    h = general_env["h"]
    aid = client.post("/api/v1/assistants", json={
        "name": "串话应用", "model_id": general_env["plain"], "system_prompt": "你是助手",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    studio_sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]
    general_sid = _new_session(client, h)

    r = client.post(f"{GENERAL}/sessions/{studio_sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"],
    }, headers=h)
    assert r.status_code == 404
    assert client.get(f"{GENERAL}/sessions/{studio_sid}/messages", headers=h).status_code == 404
    assert all(s["id"] != studio_sid for s in client.get(f"{GENERAL}/sessions", headers=h).json()["data"])

    r = client.post(f"/api/v1/sessions/{general_sid}/chat", json={"content": "你好"}, headers=h)
    assert r.status_code == 404
    # 工作室会话列表里也不出现通用会话。
    studio_list = client.get(f"/api/v1/assistants/{aid}/sessions", headers=h).json()["data"]
    assert all(s["id"] != general_sid for s in studio_list)


def test_studio_endpoints_reject_general_sessions(client, general_env):
    """S2 修复：通用会话走工作室 /sessions/* 的读/改名/删除/chat 一律 404。"""
    h = general_env["h"]
    sid = _new_session(client, h)

    assert client.get(f"/api/v1/sessions/{sid}", headers=h).status_code == 404
    assert client.get(f"/api/v1/sessions/{sid}/messages", headers=h).status_code == 404
    assert client.patch(f"/api/v1/sessions/{sid}", json={"title": "改名"}, headers=h).status_code == 404
    assert client.delete(f"/api/v1/sessions/{sid}", headers=h).status_code == 404
    r = client.post(f"/api/v1/sessions/{sid}/chat", json={"content": "你好"}, headers=h)
    assert r.status_code == 404


def test_general_session_crud_uses_general_endpoints(client, general_env):
    """S2 修复：通用会话自己的详情/改名/删除端点可用，删除后列表与消息清空。"""
    h = general_env["h"]
    sid = _new_session(client, h, "原始标题")

    detail = client.get(f"{GENERAL}/sessions/{sid}", headers=h)
    assert detail.status_code == 200 and detail.json()["data"]["title"] == "原始标题"

    renamed = client.patch(f"{GENERAL}/sessions/{sid}", json={"title": "通用改名"}, headers=h)
    assert renamed.status_code == 200 and renamed.json()["data"]["title"] == "通用改名"

    db = _db(client)
    try:
        db.add(Message(
            id="del-msg-1", conversation_id=sid, role="user", content="待删除",
        ))
        db.commit()
    finally:
        db.close()

    deleted = client.delete(f"{GENERAL}/sessions/{sid}", headers=h)
    assert deleted.status_code == 200
    assert client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).status_code == 404
    assert client.get(f"{GENERAL}/sessions", headers=h).json()["data"] == []
    db = _db(client)
    try:
        assert db.execute(select(Message).where(Message.conversation_id == sid)).scalars().all() == []
    finally:
        db.close()


def test_deleted_assistant_studio_history_stays_in_studio(client, general_env):
    """应用删除后 assistant_id 置空，但 kind=studio，历史不混入通用列表。"""
    h = general_env["h"]
    aid = client.post("/api/v1/assistants", json={
        "name": "将删除的应用", "model_id": general_env["plain"], "system_prompt": "助手",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    deleted = client.delete(f"/api/v1/assistants/{aid}", headers=h)
    assert deleted.status_code == 200, deleted.text

    # 历史仍可从工作室端点读取。
    assert client.get(f"/api/v1/sessions/{sid}", headers=h).status_code == 200
    # 不混入通用对话。
    assert client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).status_code == 404
    assert all(s["id"] != sid for s in client.get(f"{GENERAL}/sessions", headers=h).json()["data"])
    # 但因为应用已删，不能继续对话。
    r = client.post(f"/api/v1/sessions/{sid}/chat", json={"content": "继续"}, headers=h)
    assert r.status_code == 404


def test_general_session_isolated_between_users(client, general_env):
    """跨用户访问他人通用会话一律 404。"""
    from app.core.config import settings

    h = general_env["h"]
    sid = _new_session(client, h)
    client.post("/api/v1/auth/register", json={
        "username": "p3gen", "display_name": "另一个人", "password": "Other@1234",
        "invite_code": settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    h2 = _login(client, "p3gen", "Other@1234")

    assert client.get(f"{GENERAL}/sessions", headers=h2).json()["data"] == []
    assert client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h2).status_code == 404
    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"],
    }, headers=h2)
    assert r.status_code == 404


def test_general_chat_upstream_error_keeps_question(client, general_env, monkeypatch):
    """上游失败：发 error 事件，库里只留用户提问。"""
    h = general_env["h"]
    sid = _new_session(client, h)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("模拟上游 500")
        yield  # pragma: no cover

    monkeypatch.setattr("app.services.chat_service.stream_chat", broken)
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    status, body = _sse(client, h, sid, general_env["plain"], content="会失败的问题")
    assert status == 200
    assert "event: error" in body

    messages = client.get(f"{GENERAL}/sessions/{sid}/messages", headers=h).json()["data"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"] == "会失败的问题"


def test_general_compact_uses_selected_model(client, general_env, monkeypatch, fake_redis):
    """通用会话压缩用请求里选的模型，参数与通用对话一致。"""
    import asyncio
    from datetime import UTC, datetime, timedelta

    from app.models.base import new_id
    from app.services import compact_service

    h = general_env["h"]
    sid = _new_session(client, h)
    db = _db(client)
    try:
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        for index in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if index % 2 == 0 else "assistant",
                content=f"消息{index}", created_at=base + timedelta(seconds=index),
            ))
        db.commit()
    finally:
        db.close()

    seen: dict = {}

    async def fake_complete(base_url, api_key, payload):
        seen["payload"] = payload
        return "摘要内容", {"prompt": 10, "completion": 5}

    monkeypatch.setattr("app.services.compact_service.complete", fake_complete)

    # 不给 model_id 时通用会话跳过压缩。
    db = _db(client)
    try:
        assert asyncio.run(compact_service.maybe_compact(db, sid, fake_redis)) is False
    finally:
        db.close()

    db = _db(client)
    try:
        result = asyncio.run(
            compact_service.maybe_compact(db, sid, fake_redis, model_id=general_env["thinker"])
        )
        assert result is True
        conversation = db.get(Conversation, sid)
        assert conversation.summary_version == 1
        assert "摘要内容" in conversation.summary
    finally:
        db.close()
    assert seen["payload"]["model"] == "qwen3-reasoner"
    assert seen["payload"]["temperature"] == 0.7


def test_general_chat_reads_model_default_params(client, general_env, monkeypatch):
    """R1 修复：参数敏感模型从 models.params 读默认值，不再必然 400。"""
    h = general_env["h"]
    # 模拟 Kimi 这类只接受固定参数的模型。
    patched = client.patch(f"/api/v1/models/{general_env['plain']}", json={
        "params": {"temperature": 1.0, "top_p": 0.95, "max_tokens": 4096},
    }, headers=h)
    assert patched.status_code == 200, patched.text

    sid = _new_session(client, h)
    captured: list = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)

    assert _sse(client, h, sid, general_env["plain"])[0] == 200
    payload = captured[0]
    assert payload["temperature"] == 1.0
    assert payload["top_p"] == 0.95
    assert payload["max_tokens"] == 4096

    # 用户请求体仍不能传模型参数（契约不变）。
    r = client.post(f"{GENERAL}/sessions/{sid}/chat", json={
        "content": "你好", "model_id": general_env["plain"], "temperature": 0.2,
    }, headers=h)
    assert r.status_code == 422


def test_general_compact_reads_model_default_params(client, general_env, monkeypatch, fake_redis):
    """R1 修复：压缩与通用对话用同一套模型参数，避免 Kimi 压缩静默失败。"""
    import asyncio
    from datetime import UTC, datetime, timedelta

    from app.models.base import new_id
    from app.services import compact_service

    h = general_env["h"]
    patched = client.patch(f"/api/v1/models/{general_env['plain']}", json={
        "params": {"temperature": 1.0, "top_p": 0.95, "supports_thinking": False},
    }, headers=h)
    assert patched.status_code == 200

    sid = _new_session(client, h)
    db = _db(client)
    try:
        base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        for index in range(12):
            db.add(Message(
                id=new_id(), conversation_id=sid,
                role="user" if index % 2 == 0 else "assistant",
                content=f"消息{index}", created_at=base + timedelta(seconds=index),
            ))
        db.commit()
    finally:
        db.close()

    seen: dict = {}

    async def fake_complete(base_url, api_key, payload):
        seen["payload"] = payload
        return "摘要内容", {"prompt": 10, "completion": 5}

    monkeypatch.setattr("app.services.compact_service.complete", fake_complete)
    db = _db(client)
    try:
        assert asyncio.run(compact_service.maybe_compact(
            db, sid, fake_redis, model_id=general_env["plain"]
        )) is True
    finally:
        db.close()
    assert seen["payload"]["temperature"] == 1.0
    assert seen["payload"]["top_p"] == 0.95
    assert "supports_thinking" not in seen["payload"]


def test_general_endpoints_require_auth(client):
    """通用对话端点未带令牌一律 401。"""
    assert client.get(f"{GENERAL}/sessions").status_code == 401
    assert client.post(f"{GENERAL}/sessions", json={}).status_code == 401
    assert client.post(f"{GENERAL}/sessions/x/chat", json={
        "content": "你好", "model_id": "m",
    }).status_code == 401


def test_general_messages_have_no_references(client, general_env, monkeypatch):
    """通用对话消息不落引用表。"""
    h = general_env["h"]
    sid = _new_session(client, h)
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream([]))
    monkeypatch.setattr("app.api.v1.general._run_compact", lambda *_a, **_k: None)
    _sse(client, h, sid, general_env["plain"])

    db = _db(client)
    try:
        from app.models import MessageReference

        rows = db.execute(select(MessageReference)).scalars().all()
        assert rows == []
    finally:
        db.close()
