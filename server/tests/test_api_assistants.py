"""P2 T1-T2：应用 CRUD、发布门槛、知识库绑定归属校验。"""
import pytest

ASSISTANTS = "/api/v1/assistants"


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


@pytest.fixture
def model_id(client, seeded_admin):
    """创建一个可用的 LLM 模型供发布校验。"""
    h = _login(client, seeded_admin["username"], seeded_admin["password"])
    p = client.post("/api/v1/model-providers", json={
        "name": "P2测试供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    m = client.post("/api/v1/models", json={
        "provider_id": p, "model_name": "p2-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    return m, h


def test_assistant_crud_and_publish(client, model_id):
    """创建→编辑→发布→刷新仍在→删除。"""
    mid, h = model_id
    r = client.post(ASSISTANTS, json={
        "name": "售后助手", "system_prompt": "你是售后专家", "model_id": mid,
        "variables": ["{用户输入}"],
    }, headers=h)
    assert r.status_code == 200, r.text
    aid = r.json()["data"]["id"]
    assert r.json()["data"]["status"] == "draft"
    assert r.json()["data"]["params_source"] == "fallback"

    r = client.patch(f"{ASSISTANTS}/{aid}", json={"name": "售后助手v2"}, headers=h)
    assert r.status_code == 200 and r.json()["data"]["name"] == "售后助手v2"

    assert client.get(f"{ASSISTANTS}/{aid}", headers=h).json()["data"]["name"] == "售后助手v2"
    assert client.post(f"{ASSISTANTS}/{aid}/publish", headers=h).json()["data"]["status"] == "published"
    assert client.post(f"{ASSISTANTS}/{aid}/unpublish", headers=h).json()["data"]["status"] == "draft"
    assert client.delete(f"{ASSISTANTS}/{aid}", headers=h).status_code == 200
    assert client.get(f"{ASSISTANTS}/{aid}", headers=h).status_code == 404


def test_publish_requires_model(client, seeded_admin):
    """未绑定模型的发布必须被拒，避免会话开起来却调不动模型。"""
    h = _login(client, seeded_admin["username"], seeded_admin["password"])
    aid = client.post(ASSISTANTS, json={"name": "无模型"}, headers=h).json()["data"]["id"]
    r = client.post(f"{ASSISTANTS}/{aid}/publish", headers=h)
    assert r.status_code == 400
    assert "模型" in r.json()["message"]


def test_invalid_model_params_rejected(client, model_id):
    """参数越界与未知字段必须 422，不静默 clamp。"""
    mid, h = model_id
    r = client.post(ASSISTANTS, json={
        "name": "坏参数", "model_id": mid, "config": {"model_params": {"temperature": 9.9}},
    }, headers=h)
    assert r.status_code == 422
    r = client.post(ASSISTANTS, json={
        "name": "多字段", "model_id": mid, "config": {"model_params": {"unknown": 1}},
    }, headers=h)
    assert r.status_code == 422


def test_params_source_model_default(client, model_id):
    """模型默认参数应反映在 params_source 中。"""
    mid, h = model_id
    client.patch(f"/api/v1/models/{mid}", json={"params": {"temperature": 0.3}}, headers=h)
    aid = client.post(ASSISTANTS, json={"name": "带默认参数", "model_id": mid}, headers=h).json()["data"]["id"]
    detail = client.get(f"{ASSISTANTS}/{aid}", headers=h).json()["data"]
    assert detail["params_source"] == "model_default"


def test_assistant_isolated_between_users(client, seeded_admin, model_id):
    """跨用户访问他人应用 → 404。"""
    mid, _ = model_id
    h_admin = _login(client, "admin", seeded_admin["password"])
    aid = client.post(ASSISTANTS, json={"name": "管理员的", "model_id": mid}, headers=h_admin).json()["data"]["id"]
    # 建一个普通用户
    client.post("/api/v1/admin/users", json={
        "username": "memberp2", "display_name": "成员", "password": "Member@12345",
    }, headers=h_admin)
    h_member = _login(client, "memberp2", "Member@12345")
    assert client.get(f"{ASSISTANTS}/{aid}", headers=h_member).status_code == 404
    assert client.patch(f"{ASSISTANTS}/{aid}", json={"name": "改"}, headers=h_member).status_code == 404


def test_delete_assistant_keeps_sessions(client, model_id):
    """删除应用后会话仍可查看（assistant_id 置空），不能 500。"""
    from app.core.database import get_db
    from app.models import Conversation

    mid, h = model_id
    aid = client.post(ASSISTANTS, json={"name": "待删应用", "model_id": mid}, headers=h).json()["data"]["id"]
    client.post(f"{ASSISTANTS}/{aid}/publish", headers=h)
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    r = client.delete(f"{ASSISTANTS}/{aid}", headers=h)
    assert r.status_code == 200, r.text

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        conv = db.get(Conversation, sid)
        assert conv is not None
        assert conv.assistant_id is None
    finally:
        db.close()
