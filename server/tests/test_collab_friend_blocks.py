"""协作好友关系链：屏蔽、解除屏蔽、删除好友。"""
from __future__ import annotations

from app.core.database import get_db

API = "/api/v1"
COLLAB = f"{API}/collab"
ADMIN_USERS = f"{API}/admin/users"


def _login(client, username: str, password: str) -> dict:
    """登录测试账号并返回认证请求头。"""
    response = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _create_user(client, admin_headers, username: str, display_name: str, employee_no: str) -> dict:
    """通过管理员接口创建测试用户并返回用户数据。"""
    response = client.post(ADMIN_USERS, json={
        "username": username, "display_name": display_name,
        "employee_no": employee_no, "password": "Init@12345",
    }, headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["user"]


def _admin_headers(client, seeded_admin) -> dict:
    """以 seeded_admin 登录并返回认证请求头。"""
    return _login(client, seeded_admin["username"], seeded_admin["password"])


def _send_friend_request(client, alice_h, bob_id) -> str:
    """发送好友申请并返回申请 ID。"""
    sent = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob_id}, headers=alice_h)
    assert sent.status_code == 200, sent.text
    return sent.json()["data"]["id"]


def test_block_prevents_requests_and_unblock_restores(client, seeded_admin):
    """屏蔽后双向禁止申请，解除后恢复。"""
    admin = _admin_headers(client, seeded_admin)
    alice = _create_user(client, admin, "blk_alice", " Alice ", "E3001")
    carol = _create_user(client, admin, "blk_carol", " Carol ", "E3002")
    alice_h = _login(client, "blk_alice", "Init@12345")
    carol_h = _login(client, "blk_carol", "Init@12345")

    blocked = client.post(f"{COLLAB}/blocks", json={"user_id": carol["id"]}, headers=alice_h)
    assert blocked.status_code == 200, blocked.text
    assert blocked.json()["data"]["user"]["id"] == carol["id"]
    # 幂等：重复屏蔽不新增记录。
    assert client.post(f"{COLLAB}/blocks", json={"user_id": carol["id"]}, headers=alice_h).status_code == 200
    blocks = client.get(f"{COLLAB}/blocks", headers=alice_h).json()["data"]
    assert [item["user"]["id"] for item in blocks] == [carol["id"]]

    # 双向都被禁止发起申请；解除后恢复。
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": carol["id"]}, headers=alice_h).status_code == 403
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": alice["id"]}, headers=carol_h).status_code == 403
    assert client.post(f"{COLLAB}/blocks", json={"user_id": alice["id"]}, headers=alice_h).status_code == 400
    assert client.post(f"{COLLAB}/blocks", json={"user_id": "missing"}, headers=alice_h).status_code == 404
    assert client.delete(f"{COLLAB}/blocks/{carol['id']}", headers=alice_h).status_code == 200
    assert client.get(f"{COLLAB}/blocks", headers=alice_h).json()["data"] == []
    assert client.delete(f"{COLLAB}/blocks/{carol['id']}", headers=alice_h).status_code == 404
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": carol["id"]}, headers=alice_h).status_code == 200
    assert client.get(f"{COLLAB}/blocks").status_code == 401

    db = _db(client)
    try:
        from app.models import AuditLog
        actions = {row.action for row in db.query(AuditLog).filter(
            AuditLog.target_type == "friend"
        ).all()}
    finally:
        db.close()
    assert {"friend.block", "friend.unblock"} <= actions


def test_block_cancels_pending_request_and_accept_is_blocked(client, seeded_admin):
    """屏蔽会取消待处理申请并阻止接受。"""
    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "pend_alice", "王五", "E3101")
    carol = _create_user(client, admin, "pend_carol", "赵六", "E3102")
    alice_h = _login(client, "pend_alice", "Init@12345")
    carol_h = _login(client, "pend_carol", "Init@12345")

    sent = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": carol["id"]}, headers=alice_h)
    assert sent.status_code == 200
    request_id = sent.json()["data"]["id"]
    assert client.post(f"{COLLAB}/blocks", json={"user_id": carol["id"]}, headers=alice_h).status_code == 200
    # 屏蔽后待处理申请已取消；对方不能接受旧申请。
    assert client.post(f"{COLLAB}/friend-requests/{request_id}/accept", headers=carol_h).status_code == 409
    assert client.get(
        f"{COLLAB}/friend-requests", params={"direction": "outgoing", "status": "pending"}, headers=alice_h,
    ).json()["data"] == []
    assert client.delete(f"{COLLAB}/blocks/{carol['id']}", headers=alice_h).status_code == 200


def test_delete_friend_removes_relationship_and_keeps_ability_to_reapply(client, seeded_admin):
    """删除好友后关系消失且可以重新申请。"""
    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "del_alice", "甲", "E3201")
    bob = _create_user(client, admin, "del_bob", "乙", "E3202")
    alice_h = _login(client, "del_alice", "Init@12345")
    bob_h = _login(client, "del_bob", "Init@12345")

    request_id = _send_friend_request(client, alice_h, bob["id"])
    assert client.post(f"{COLLAB}/friend-requests/{request_id}/accept", headers=bob_h).status_code == 200
    assert client.get(f"{COLLAB}/friends", headers=alice_h).json()["data"][0]["user"]["id"] == bob["id"]

    deleted = client.delete(f"{COLLAB}/friends/{bob['id']}", headers=alice_h)
    assert deleted.status_code == 200
    assert client.get(f"{COLLAB}/friends", headers=alice_h).json()["data"] == []
    assert client.get(f"{COLLAB}/friends", headers=bob_h).json()["data"] == []
    assert client.delete(f"{COLLAB}/friends/{bob['id']}", headers=alice_h).status_code == 404

    # 删除后可以重新申请。
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h).status_code == 200

    db = _db(client)
    try:
        from app.models import AuditLog
        actions = {row.action for row in db.query(AuditLog).filter(
            AuditLog.target_type == "friend"
        ).all()}
    finally:
        db.close()
    assert "friend.delete" in actions


def _db(client):
    """取得当前测试客户端的数据库会话。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)
