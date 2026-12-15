"""W1：内部系统账号对管理端完全不可见，通知也不落真人通知表。"""
from sqlalchemy import select

from app.core.config import settings
from app.core.database import get_db
from app.models import KnowledgeBase, Notification, User
from app.services import notification_service

SYSTEM_ID = "00000000-0000-0000-0000-000000000001"
SYSTEM_NAME = "__system_general_kb__"
ADMIN_USERS = "/api/v1/admin/users"


def _headers(client, seeded_admin):
    r = client.post("/api/v1/auth/login", json={
        "username": seeded_admin["username"], "password": seeded_admin["password"],
    })
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _session(client):
    gen = client.app.dependency_overrides[get_db]()
    return gen, next(gen)


def test_system_user_invisible_to_admin_endpoints(client, seeded_admin):
    """系统账号不能被列、改、重置密码或删除（删了会级联掉内部知识库）。"""
    gen, db = _session(client)
    try:
        if db.get(User, SYSTEM_ID) is None:
            db.add(User(
                id=SYSTEM_ID, username=SYSTEM_NAME, display_name="系统内部知识库",
                password_hash="!disabled!", role="system", status="disabled",
            ))
            db.commit()
    finally:
        db.close()
        gen.close()

    h = _headers(client, seeded_admin)
    listed = client.get(ADMIN_USERS, headers=h)
    assert listed.status_code == 200
    assert SYSTEM_ID not in [row["id"] for row in listed.json()["data"]]

    for method, path, payload in (
        ("PATCH", f"{ADMIN_USERS}/{SYSTEM_ID}", {"display_name": "改了"}),
        ("POST", f"{ADMIN_USERS}/{SYSTEM_ID}/reset-password", {"password": "New@12345"}),
        ("DELETE", f"{ADMIN_USERS}/{SYSTEM_ID}", None),
    ):
        r = client.request(method, path, headers=h, json=payload)
        assert r.status_code == 404, (method, path, r.text)


def test_system_user_cannot_login(client):
    """禁用状态的系统账号不能登录（即使密码猜对也不能）。"""
    r = client.post("/api/v1/auth/login", json={
        "username": SYSTEM_NAME, "password": "anything",
    })
    assert r.status_code in (400, 401, 403)


def test_notification_skips_system_user(client):
    """内部文档处理不产生真人通知，避免文档名进通知表。"""
    gen, db = _session(client)
    try:
        if db.get(User, SYSTEM_ID) is None:
            db.add(User(
                id=SYSTEM_ID, username=SYSTEM_NAME, display_name="系统内部知识库",
                password_hash="!disabled!", role="system", status="disabled",
            ))
            db.commit()
        before = db.execute(select(Notification.id)).all()
        assert notification_service.notify(
            db, user_id=SYSTEM_ID, notify_type="kb_ready", content="秘密文档名.md"
        ) is False
        after = db.execute(select(Notification.id)).all()
        assert after == before
    finally:
        db.close()
        gen.close()


def test_internal_kb_not_in_user_kb_list(client, seeded_admin):
    """内部 KB 属于系统账号，普通用户在自己的列表里看不到。"""
    gen, db = _session(client)
    try:
        if db.get(User, SYSTEM_ID) is None:
            db.add(User(
                id=SYSTEM_ID, username=SYSTEM_NAME, display_name="系统内部知识库",
                password_hash="!disabled!", role="system", status="disabled",
            ))
            db.flush()
        kb = KnowledgeBase(
            id="internal-kb-for-test", owner_id=SYSTEM_ID, name="内部专用库",
            description="", embedding_model=settings.embedding_model_name,
            embedding_dim=settings.embedding_dim, doc_count=0, size_bytes=0,
        )
        if db.get(KnowledgeBase, kb.id) is None:
            db.add(kb)
        db.commit()
    finally:
        db.close()
        gen.close()

    h = _headers(client, seeded_admin)
    r = client.get("/api/v1/knowledge-bases", headers=h)
    assert r.status_code == 200
    assert all(row["id"] != "internal-kb-for-test" for row in r.json()["data"])
