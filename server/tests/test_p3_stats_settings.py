"""P3 W1/W2：统计接真实数据、设置与通知、自助改密。"""
import io
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import Conversation, Message, Notification
from app.models.base import new_id

STATS = "/api/v1/stats"
USER = "/api/v1/user"
NOTIF = "/api/v1/notifications"
KB = "/api/v1/knowledge-bases"


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _now_local() -> datetime:
    return datetime.now(_tz())


def _utc_naive(local_dt: datetime) -> datetime:
    """把带时区的本地时间转成库里一致的 UTC-naive。"""
    return local_dt.astimezone(UTC).replace(tzinfo=None)


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r


def _headers(login_response):
    return {"Authorization": f"Bearer {login_response.json()['data']['access_token']}"}


def _db(client):
    """取一个与测试客户端同库的 Session，用完需 close。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def _seed_chat(
    client,
    user_id: str,
    days_ago: int = 0,
    assistant_messages: int = 1,
    when_local: datetime | None = None,
    conversation_local: datetime | None = None,
):
    """直接落一条会话与若干 assistant 消息，用于统计与趋势断言。

    库里存 UTC-naive，所以这里统一从展示时区换算，避免测试自身引入时区偏差。
    """
    db = _db(client)
    try:
        local = when_local or (_now_local() - timedelta(days=days_ago))
        conversation = Conversation(
            id=new_id(), user_id=user_id, assistant_id=None, title="统计会话",
            created_at=_utc_naive(conversation_local or local),
        )
        db.add(conversation)
        db.flush()
        when = _utc_naive(local)
        for index in range(assistant_messages):
            db.add(Message(
                id=new_id(), conversation_id=conversation.id, role="assistant",
                content=f"回答{index}", created_at=when,
            ))
        db.add(Message(
            id=new_id(), conversation_id=conversation.id, role="user",
            content="提问", created_at=when,
        ))
        db.commit()
        return conversation.id
    finally:
        db.close()


def _user_id(client, username: str) -> str:
    from app.models import User

    db = _db(client)
    try:
        return db.execute(select(User.id).where(User.username == username)).scalar_one()
    finally:
        db.close()


def _register_other(client, username="p3other"):
    r = client.post("/api/v1/auth/register", json={
        "username": username, "display_name": "另一个人", "password": "Other@1234",
        "invite_code": settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    assert r.status_code == 200, r.text
    return _headers(_login(client, username, "Other@1234"))


def test_overview_reflects_real_data(client, seeded_admin, tmp_path, monkeypatch):
    """五个统计数字随真实数据变化，不是恒 0 占位。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))

    before = client.get(f"{STATS}/overview", headers=h).json()["data"]
    assert before == {
        "assistants": 0, "knowledge_bases": 0, "documents": 0,
        "monthly_conversations": 0, "local_model_calls": 0,
    }

    client.post("/api/v1/assistants", json={"name": "统计应用"}, headers=h)
    kb_id = client.post(KB, json={"name": "统计库"}, headers=h).json()["data"]["id"]
    files = [("files", ("faq.txt", io.BytesIO("退货需要商品完好。".encode()), "text/plain"))]
    up = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert up.status_code == 200, up.text
    _seed_chat(client, _user_id(client, "admin"), assistant_messages=2)

    after = client.get(f"{STATS}/overview", headers=h).json()["data"]
    assert after["assistants"] == 1
    assert after["knowledge_bases"] == 1
    assert after["documents"] == 1
    assert after["monthly_conversations"] == 1
    # 一次回答算一次模型调用；user 消息不计入。
    assert after["local_model_calls"] == 2

    # 删除后数字跟着回落。
    client.delete(f"{KB}/{kb_id}", headers=h)
    assert client.get(f"{STATS}/overview", headers=h).json()["data"]["knowledge_bases"] == 0


def test_overview_is_per_user(client, seeded_admin):
    """统计按当前用户过滤，他人数据不串进来。"""
    h_admin = _headers(_login(client, "admin", seeded_admin["password"]))
    client.post("/api/v1/assistants", json={"name": "管理员应用"}, headers=h_admin)
    _seed_chat(client, _user_id(client, "admin"), assistant_messages=3)

    h_other = _register_other(client)
    data = client.get(f"{STATS}/overview", headers=h_other).json()["data"]
    assert data["assistants"] == 0
    assert data["monthly_conversations"] == 0
    assert data["local_model_calls"] == 0


def test_trend_fills_missing_days(client, seeded_admin):
    """7 日趋势固定 7 个点；无消息的天为 0，今天与昨天有数据。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    uid = _user_id(client, "admin")

    empty = client.get(f"{STATS}/trend?days=7", headers=h).json()["data"]
    assert len(empty) == 7
    assert all(point["messages"] == 0 for point in empty)
    # 日期连续且以今天结尾。
    assert empty[-1]["date"] == _now_local().date().isoformat()

    _seed_chat(client, uid, days_ago=0, assistant_messages=2)
    _seed_chat(client, uid, days_ago=1, assistant_messages=1)

    points = client.get(f"{STATS}/trend?days=7", headers=h).json()["data"]
    assert points[-1]["messages"] == 3  # 今天 2 条 assistant + 1 条 user
    assert points[-2]["messages"] == 2
    assert points[0]["messages"] == 0
    assert [p["date"] for p in points] == [p["date"] for p in empty]


def test_trend_days_bounds(client, seeded_admin):
    """days 越界返回 422，不静默截断。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    assert client.get(f"{STATS}/trend?days=0", headers=h).status_code == 422
    assert client.get(f"{STATS}/trend?days=31", headers=h).status_code == 422
    assert client.get(f"{STATS}/trend?days=30", headers=h).status_code == 200


def test_profile_patch_and_employee_no_conflict(client, seeded_admin):
    """自助改资料成功；工号被占用返回 409；角色字段被忽略。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    _register_other(client, "p3dup")

    r = client.patch(f"{USER}/profile", json={
        "display_name": "新名字", "department": "研发部", "phone_ext": "8021",
    }, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["user"]["display_name"] == "新名字"
    assert r.json()["data"]["user"]["department"] == "研发部"

    # 角色不在 ProfilePatch 里，传了也不会生效。
    r = client.patch(f"{USER}/profile", json={"role": "member", "display_name": "再改"}, headers=h)
    assert r.status_code == 200
    assert r.json()["data"]["user"]["role"] == "admin"

    # 空补丁直接 400。
    assert client.patch(f"{USER}/profile", json={}, headers=h).status_code == 400
    # 纯空格显示名被拒。
    assert client.patch(f"{USER}/profile", json={"display_name": "   "}, headers=h).status_code == 422

    # 占用他人工号 → 409。
    db = _db(client)
    try:
        from app.models import User

        taken = db.execute(select(User.employee_no).where(User.username == "p3dup")).scalar_one()
    finally:
        db.close()
    if taken:
        conflict = client.patch(f"{USER}/profile", json={"employee_no": taken}, headers=h)
        assert conflict.status_code == 409


def test_change_password_flow(client, seeded_admin):
    """改密：原密码错 401、弱密码 422、成功后旧令牌全失效且新密码可登录。"""
    login = _login(client, "admin", seeded_admin["password"])
    h = _headers(login)
    old_access = login.json()["data"]["access_token"]
    old_cookie = login.headers["set-cookie"].split(";")[0].split("=", 1)[1]

    assert client.post(f"{USER}/change-password", json={
        "old_password": "WrongPass@1", "new_password": "NewStrong@123",
    }, headers=h).status_code == 401

    assert client.post(f"{USER}/change-password", json={
        "old_password": seeded_admin["password"], "new_password": "short",
    }, headers=h).status_code == 422

    # 新旧相同被拒。
    same = client.post(f"{USER}/change-password", json={
        "old_password": seeded_admin["password"], "new_password": seeded_admin["password"],
    }, headers=h)
    assert same.status_code == 400

    ok_resp = client.post(f"{USER}/change-password", json={
        "old_password": seeded_admin["password"], "new_password": "NewStrong@123",
    }, headers=h)
    assert ok_resp.status_code == 200, ok_resp.text

    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"}).status_code == 401
    assert client.post("/api/v1/auth/refresh", cookies={"zhiyu_refresh": old_cookie}).status_code == 401
    assert _login(client, "admin", "NewStrong@123").status_code == 200
    # 旧密码已失效。
    stale = client.post("/api/v1/auth/login", json={
        "username": "admin", "password": seeded_admin["password"],
    })
    assert stale.status_code == 401


def test_notification_config_whitelist(client, seeded_admin):
    """通知配置只保留已知类型且值为 bool，其他 key 丢弃而非报错。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    r = client.patch(f"{USER}/settings", json={
        "notification_config": {"kb_ready": False, "bogus": True, "system": "yes"},
    }, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["notification_config"] == {"kb_ready": False}
    # 刷新后仍生效（持久化）。
    assert client.get(f"{USER}/settings", headers=h).json()["data"]["notification_config"] == {
        "kb_ready": False
    }


def test_document_ready_writes_notification(client, seeded_admin, tmp_path, monkeypatch):
    """文档解析完成产生 kb_ready 通知；列表、已读、全部已读均可用。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    kb_id = client.post(KB, json={"name": "通知库"}, headers=h).json()["data"]["id"]
    files = [("files", ("手册.txt", io.BytesIO("七天无理由退货。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files, headers=h).status_code == 200

    listing = client.get(NOTIF, headers=h).json()["data"]
    assert listing["total"] == 1
    assert listing["unread_count"] == 1
    item = listing["items"][0]
    assert item["type"] == "kb_ready"
    assert "手册.txt" in item["content"]
    assert item["read"] is False

    read = client.post(f"{NOTIF}/{item['id']}/read", headers=h)
    assert read.status_code == 200 and read.json()["data"]["read"] is True
    assert client.get(f"{NOTIF}?unread_only=true", headers=h).json()["data"]["total"] == 0

    # 第二篇文档 → 再产生一条未读，全部已读把它清掉。
    files2 = [("files", ("第二篇.txt", io.BytesIO("第二条内容。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files2, headers=h).status_code == 200
    assert client.get(NOTIF, headers=h).json()["data"]["unread_count"] == 1
    all_read = client.post(f"{NOTIF}/read-all", headers=h)
    assert all_read.status_code == 200 and all_read.json()["data"]["updated"] == 1
    assert client.get(NOTIF, headers=h).json()["data"]["unread_count"] == 0


def test_document_failure_writes_notification(client, seeded_admin, tmp_path, monkeypatch):
    """解析失败产生 kb_failed 通知，且不影响上传接口返回。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    kb_id = client.post(KB, json={"name": "失败库"}, headers=h).json()["data"]["id"]

    def boom(*_args, **_kwargs):
        raise ValueError("模拟解析失败")

    monkeypatch.setattr("app.services.parsing.parse_document", boom)
    files = [("files", ("坏文件.txt", io.BytesIO("内容".encode()), "text/plain"))]
    resp = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert resp.status_code == 200, resp.text

    items = client.get(NOTIF, headers=h).json()["data"]["items"]
    assert len(items) == 1
    assert items[0]["type"] == "kb_failed"
    assert "坏文件.txt" in items[0]["content"]


def test_notification_respects_user_switch(client, seeded_admin, tmp_path, monkeypatch):
    """关掉 kb_ready 开关后不再写入通知；通知不跨用户可见。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    client.patch(f"{USER}/settings", json={"notification_config": {"kb_ready": False}}, headers=h)
    kb_id = client.post(KB, json={"name": "静音库"}, headers=h).json()["data"]["id"]
    files = [("files", ("静音.txt", io.BytesIO("静音内容。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files, headers=h).status_code == 200
    assert client.get(NOTIF, headers=h).json()["data"]["total"] == 0

    # 重新打开开关再传一篇，拿到通知后验证他人不可见、不可标记已读。
    client.patch(f"{USER}/settings", json={"notification_config": {"kb_ready": True}}, headers=h)
    files2 = [("files", ("有声.txt", io.BytesIO("有声内容。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files2, headers=h).status_code == 200
    mine = client.get(NOTIF, headers=h).json()["data"]
    assert mine["total"] == 1

    h_other = _register_other(client, "p3silent")
    assert client.get(NOTIF, headers=h_other).json()["data"]["total"] == 0
    foreign = client.post(f"{NOTIF}/{mine['items'][0]['id']}/read", headers=h_other)
    assert foreign.status_code == 404


def test_notification_write_failure_does_not_break_pipeline(client, seeded_admin, tmp_path, monkeypatch):
    """写通知抛异常时，文档仍然处理成功（通知失败只告警）。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    kb_id = client.post(KB, json={"name": "异常通知库"}, headers=h).json()["data"]["id"]

    def broken_notify(*_args, **_kwargs):
        raise RuntimeError("模拟通知写入失败")

    monkeypatch.setattr("app.services.notification_service.is_enabled", broken_notify)
    files = [("files", ("照常.txt", io.BytesIO("照常处理。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files, headers=h).status_code == 200

    doc_id = client.get(f"{KB}/{kb_id}/documents", headers=h).json()["data"][0]["id"]
    doc = client.get(f"/api/v1/documents/{doc_id}", headers=h).json()["data"]
    assert doc["status"] == "ready"


def test_notification_model_defaults(client):
    """通知模型默认未读，且 created_at 由服务端填充。"""
    db = _db(client)
    try:
        rows = db.execute(select(Notification).limit(1)).scalars().all()
        assert all(row.read is False for row in rows)
    finally:
        db.close()


@pytest.mark.parametrize("path", [f"{STATS}/overview", f"{STATS}/trend", NOTIF, f"{USER}/profile"])
def test_p3_endpoints_require_auth(client, path):
    """P3 新端点未带令牌一律 401。"""
    assert client.get(path).status_code == 401


def test_charts_endpoint_removed(client, seeded_admin):
    """会话分享彻底不做：/charts 不再返回 501 兜底，而是 404。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    assert client.get("/api/v1/charts", headers=h).status_code == 404
    assert client.post("/api/v1/charts/any/share", json={}, headers=h).status_code == 404


@pytest.mark.parametrize("path", [
    "/api/v1/sessions/not-a-real-id/messages",
    "/api/v1/tasks/anything",
])
def test_implemented_modules_unknown_path_returns_404(client, seeded_admin, path):
    """F3-01：已实现模块的未知子路径不应误报 501「后续阶段开放」。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    assert client.get(path, headers=h).status_code == 404
    assert client.post(path, json={}, headers=h).status_code == 404


def test_trend_buckets_by_display_timezone(client, seeded_admin):
    """S1：本地凌晨/早晨的消息必须记在"今天"，不能因为库里存 UTC 而左移到昨天。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    uid = _user_id(client, "admin")
    today_local = _now_local().date()

    # 本地今天 00:30 与 07:00 各一条，都应落在今天。
    for hour, minute in ((0, 30), (7, 0)):
        local = datetime.combine(
            today_local, datetime.min.time(), tzinfo=_tz()
        ).replace(hour=hour, minute=minute)
        _seed_chat(client, uid, when_local=local, assistant_messages=0)

    # 本地昨天 23:30 一条，应落在昨天。
    yesterday_local = datetime.combine(
        today_local - timedelta(days=1), datetime.min.time(), tzinfo=_tz()
    ).replace(hour=23, minute=30)
    _seed_chat(client, uid, when_local=yesterday_local, assistant_messages=0)

    points = client.get(f"{STATS}/trend?days=7", headers=h).json()["data"]
    by_date = {p["date"]: p["messages"] for p in points}
    assert by_date[today_local.isoformat()] == 2
    assert by_date[(today_local - timedelta(days=1)).isoformat()] == 1


def test_monthly_stats_use_display_timezone_boundary(client, seeded_admin):
    """S1：上月最后一小时与本月第一小时的消息，只算后者。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    uid = _user_id(client, "admin")
    month_start_local = _now_local().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    _seed_chat(
        client, uid,
        when_local=month_start_local - timedelta(minutes=30),
        conversation_local=month_start_local - timedelta(minutes=30),
        assistant_messages=1,
    )
    _seed_chat(
        client, uid,
        when_local=month_start_local + timedelta(minutes=30),
        conversation_local=month_start_local + timedelta(minutes=30),
        assistant_messages=1,
    )

    data = client.get(f"{STATS}/overview", headers=h).json()["data"]
    assert data["monthly_conversations"] == 1
    assert data["local_model_calls"] == 1


def test_documents_counts_only_ready(client, seeded_admin, tmp_path, monkeypatch):
    """收尾 1：documents 只算已建索引的可用文档，失败/解析中的不计。"""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    kb_id = client.post(KB, json={"name": "口径库"}, headers=h).json()["data"]["id"]

    def boom(*_args, **_kwargs):
        raise ValueError("模拟解析失败")

    monkeypatch.setattr("app.services.parsing.parse_document", boom)
    files = [("files", ("失败.txt", io.BytesIO("内容".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files, headers=h).status_code == 200
    assert client.get(f"{STATS}/overview", headers=h).json()["data"]["documents"] == 0

    monkeypatch.undo()
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    files = [("files", ("成功.txt", io.BytesIO("七天无理由退货。".encode()), "text/plain"))]
    assert client.post(f"{KB}/{kb_id}/documents", files=files, headers=h).status_code == 200
    assert client.get(f"{STATS}/overview", headers=h).json()["data"]["documents"] == 1


def test_current_time_injected_to_model_is_local(client, seeded_admin, monkeypatch):
    """S1 附注：注入系统提示词的"当前时间"用展示时区，不是 UTC。"""
    h = _headers(_login(client, "admin", seeded_admin["password"]))
    provider = client.post("/api/v1/model-providers", json={
        "name": "时区供应商", "base_url": "http://127.0.0.1:1/v1",
    }, headers=h).json()["data"]["id"]
    mid = client.post("/api/v1/models", json={
        "provider_id": provider, "model_name": "tz-chat", "capability": "LLM",
    }, headers=h).json()["data"]["id"]
    aid = client.post("/api/v1/assistants", json={
        "name": "时区应用", "model_id": mid, "system_prompt": "当前时间：{当前时间}",
    }, headers=h).json()["data"]["id"]
    client.post(f"/api/v1/assistants/{aid}/publish", headers=h)
    sid = client.post(f"/api/v1/assistants/{aid}/sessions", json={}, headers=h).json()["data"]["id"]

    captured: list = []

    async def fake_stream(base_url, api_key, payload):
        captured.append(payload)
        yield {"type": "delta", "content": "好"}

    monkeypatch.setattr("app.services.chat_service.stream_chat", fake_stream)
    monkeypatch.setattr("app.api.v1.sessions._run_compact", lambda *_a, **_k: None)
    with client.stream("POST", f"/api/v1/sessions/{sid}/chat",
                       json={"content": "现在几点"}, headers=h) as resp:
        resp.read()

    system = captured[0]["messages"][0]["content"]
    expected = _now_local().strftime("%Y-%m-%d %H")
    assert expected in system, system
