"""工作室应用对话的深度思考开关：显式覆盖、模型能力校验与思考过程落库。"""
import pytest

SESSIONS = "/api/v1/sessions"


def _login(client, username, password):
    """登录并返回 Bearer 头。"""
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _create_published_app(client, h, model_id, name):
    """创建并发布一个绑定指定模型的工作室应用。"""
    aid = client.post("/api/v1/assistants", json={
        "name": name, "model_id": model_id, "system_prompt": "你是测试助手",
    }, headers=h).json()["data"]["id"]
    published = client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    assert published.status_code == 200, published.text
    return aid


def _new_session(client, h, assistant_id):
    """为已发布应用创建一个新会话并返回会话 ID。"""
    r = client.post(f"/api/v1/assistants/{assistant_id}/sessions", json={}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def _sse_chat(client, h, session_id, content, enable_thinking=None):
    """调用工作室对话 SSE，返回状态码与解码后的响应体；不传开关时不带该字段。"""
    body = {"content": content}
    if enable_thinking is not None:
        body["enable_thinking"] = enable_thinking
    with client.stream("POST", f"{SESSIONS}/{session_id}/chat", json=body, headers=h) as resp:
        return resp.status_code, resp.read().decode("utf-8")


def _fake_stream(captured, reasoning="先分析问题"):
    """构造可控上游流：按需产出 reasoning/delta/usage，并记录请求体。"""
    async def fake(base_url, api_key, payload):
        captured.append(payload)
        if reasoning:
            yield {"type": "reasoning", "content": reasoning}
        yield {"type": "delta", "content": "最终回答"}
        yield {"type": "usage", "usage": {"prompt": 8, "completion": 3}}
    return fake


@pytest.fixture
def studio_env(client, seeded_admin):
    """建供应商与两个工作室模型（一个支持深度思考、一个不支持）并返回管理员头。"""
    h = _login(client, "admin", seeded_admin["password"])
    provider_id = client.post("/api/v1/model-providers", json={
        "name": "工作室思考供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    plain = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "studio-plain-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    thinker = client.post("/api/v1/models", json={
        "provider_id": provider_id, "model_name": "qwen3-reasoner", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    return {"h": h, "plain": plain, "thinker": thinker}


def test_studio_chat_thinking_switch_overrides_payload(client, studio_env, monkeypatch):
    """请求 enable_thinking=true/false 会覆盖上游开关，并只在下发时产出思考过程。"""
    h = studio_env["h"]
    aid = _create_published_app(client, h, studio_env["thinker"], "思考助手")
    sid = _new_session(client, h, aid)
    captured: list[dict] = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))

    status, body_on = _sse_chat(client, h, sid, "解释一下方案", enable_thinking=True)
    assert status == 200
    assert "event: reasoning" in body_on
    assert "先分析问题" in body_on
    assert "event: delta" in body_on
    assert captured[0]["chat_template_kwargs"] == {"enable_thinking": True}

    messages = client.get(f"{SESSIONS}/{sid}/messages", headers=h).json()["data"]
    assistant = messages[-1]
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "最终回答"
    assert assistant["reasoning_content"] == "先分析问题"

    status, body_off = _sse_chat(client, h, sid, "关掉思考再回答", enable_thinking=False)
    assert status == 200
    assert "event: reasoning" not in body_off
    assert captured[1]["chat_template_kwargs"] == {"enable_thinking": False}

    messages_after = client.get(f"{SESSIONS}/{sid}/messages", headers=h).json()["data"]
    assert len(messages_after) == 4
    assert messages_after[-1]["reasoning_content"] is None
    assert messages_after[-1]["content"] == "最终回答"


def test_studio_chat_thinking_rejected_for_plain_model(client, studio_env, monkeypatch):
    """不支持深度思考的模型收到 enable_thinking=true 时返回明确 SSE 错误且不落库。"""
    h = studio_env["h"]
    aid = _create_published_app(client, h, studio_env["plain"], "普通助手")
    sid = _new_session(client, h, aid)
    captured: list[dict] = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured))

    status, body = _sse_chat(client, h, sid, "打开深度思考", enable_thinking=True)
    assert status == 200
    assert "event: error" in body
    assert "当前模型不支持深度思考" in body
    assert captured == []
    assert client.get(f"{SESSIONS}/{sid}/messages", headers=h).json()["data"] == []


def test_studio_chat_thinking_omitted_keeps_default(client, studio_env, monkeypatch):
    """不传 enable_thinking 时保持原有行为：不额外开启思考、不报错。"""
    h = studio_env["h"]
    aid = _create_published_app(client, h, studio_env["thinker"], "默认参数助手")
    sid = _new_session(client, h, aid)
    captured: list[dict] = []
    monkeypatch.setattr("app.services.chat_service.stream_chat", _fake_stream(captured, reasoning=""))

    status, body = _sse_chat(client, h, sid, "普通提问")
    assert status == 200
    assert "event: delta" in body
    assert "event: reasoning" not in body
    assert captured[0]["chat_template_kwargs"] == {"enable_thinking": False}
