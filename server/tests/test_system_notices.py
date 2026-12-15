"""系统公告：管理员编辑/发布/下线/删除，普通用户读取已发布公告。"""
from __future__ import annotations

from app.core.database import get_db

API = "/api/v1"
ADMIN = f"{API}/admin/system-notices"
PUBLIC = f"{API}/system-notices"


def _login(client, username: str, password: str) -> dict:
    response = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _admin_headers(client, seeded_admin) -> dict:
    return _login(client, "admin", seeded_admin["password"])


def _db(client):
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def _create_notice(client, headers, **overrides):
    body = {
        "title": "测试公告",
        "category": "update",
        "summary": "摘要",
        "content": "公告正文内容",
        "pinned": False,
        "published": False,
    }
    body.update(overrides)
    response = client.post(ADMIN, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_public_list_only_published_and_admin_crud(client, seeded_admin):
    headers = _admin_headers(client, seeded_admin)
    draft = _create_notice(client, headers, title="草稿公告", published=False)
    published = _create_notice(
        client, headers, title="已发布公告", published=True, pinned=True, category="patch",
    )
    assert published["published_at"] is not None
    assert published["category"] == "patch"

    public = client.get(PUBLIC, headers=headers).json()["data"]
    assert [item["title"] for item in public] == ["已发布公告"]

    admin_list = client.get(ADMIN, headers=headers).json()["data"]
    assert {item["id"] for item in admin_list} == {draft["id"], published["id"]}

    # 草稿发布后进入公开列表。
    response = client.patch(f"{ADMIN}/{draft['id']}", json={"published": True}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["published"] is True
    assert response.json()["data"]["published_at"] is not None
    public = client.get(PUBLIC, headers=headers).json()["data"]
    assert {item["id"] for item in public} == {draft["id"], published["id"]}

    # 编辑标题/正文/摘要，空摘要自动从正文派生。
    response = client.patch(
        f"{ADMIN}/{draft['id']}",
        json={"title": "修改后的公告", "content": "新的正文内容", "summary": ""},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["title"] == "修改后的公告"
    assert body["summary"].startswith("新的正文内容")

    # 下线后公开列表不可见，但管理员仍可见。
    response = client.patch(f"{ADMIN}/{draft['id']}", json={"published": False}, headers=headers)
    assert response.status_code == 200
    assert response.json()["data"]["published"] is False
    public = client.get(PUBLIC, headers=headers).json()["data"]
    assert {item["id"] for item in public} == {published["id"]}

    # 删除。
    response = client.delete(f"{ADMIN}/{draft['id']}", headers=headers)
    assert response.status_code == 200
    admin_list = client.get(ADMIN, headers=headers).json()["data"]
    assert {item["id"] for item in admin_list} == {published["id"]}

    # 审计记录包含公告操作。
    db = _db(client)
    try:
        from app.models import AuditLog
        actions = {
            row.action for row in db.query(AuditLog).filter(
                AuditLog.target_type == "system_notice"
            ).all()
        }
    finally:
        db.close()
    assert {"system_notice.create", "system_notice.publish", "system_notice.update", "system_notice.delete"} <= actions


def test_system_notice_permissions_and_validation(client, seeded_admin):
    headers = _admin_headers(client, seeded_admin)
    # 未登录不可读取。
    assert client.get(PUBLIC).status_code == 401
    assert client.post(ADMIN, json={"title": "x", "content": "y"}).status_code == 401

    # 创建一个普通成员，验证管理员接口被拒绝。
    response = client.post(f"{API}/admin/users", json={
        "username": "notice_member", "display_name": "公告成员",
        "password": "Member@12345", "role": "member",
    }, headers=headers)
    assert response.status_code == 200, response.text
    member_headers = _login(client, "notice_member", "Member@12345")
    assert client.get(PUBLIC, headers=member_headers).status_code == 200
    assert client.get(ADMIN, headers=member_headers).status_code == 403
    assert client.post(ADMIN, json={"title": "x", "content": "y"}, headers=member_headers).status_code == 403

    # 参数校验：空标题/内容、非法类型。
    assert client.post(ADMIN, json={"title": "", "content": "y"}, headers=headers).status_code == 422
    assert client.post(ADMIN, json={"title": "x", "content": ""}, headers=headers).status_code == 422
    assert client.post(ADMIN, json={
        "title": "x", "content": "y", "category": "unknown",
    }, headers=headers).status_code == 422
    assert client.post(ADMIN, json={
        "title": "   ", "content": "y",
    }, headers=headers).status_code == 400
