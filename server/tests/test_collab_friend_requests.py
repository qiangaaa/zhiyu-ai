"""协作好友申请：搜索、发送、列表、接受/拒绝/撤回、好友列表。"""
from __future__ import annotations

from app.core.database import get_db

API = "/api/v1"
COLLAB = f"{API}/collab"
ADMIN_USERS = f"{API}/admin/users"


def _login(client, username: str, password: str) -> dict:
    response = client.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def _create_user(client, admin_headers, username: str, display_name: str, employee_no: str) -> dict:
    response = client.post(ADMIN_USERS, json={
        "username": username, "display_name": display_name,
        "employee_no": employee_no, "password": "Init@12345",
    }, headers=admin_headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["user"]


def _admin_headers(client, seeded_admin) -> dict:
    return _login(client, seeded_admin["username"], seeded_admin["password"])


def _db(client):
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def test_search_and_friend_request_lifecycle(client, seeded_admin):
    admin = _admin_headers(client, seeded_admin)
    alice = _create_user(client, admin, "alice", "张三", "E1001")
    bob = _create_user(client, admin, "bob", "李四", "E1002")
    alice_h = _login(client, "alice", "Init@12345")
    bob_h = _login(client, "bob", "Init@12345")

    # 工号精确、姓名前缀、用户名精确；排除自己和停用/系统账号。
    found = client.get(f"{COLLAB}/users/search", params={"q": "E1002"}, headers=alice_h).json()["data"]
    assert [item["id"] for item in found] == [bob["id"]]
    assert client.get(f"{COLLAB}/users/search", params={"q": "李"}, headers=alice_h).json()["data"][0]["id"] == bob["id"]
    assert client.get(f"{COLLAB}/users/search", params={"q": "bob"}, headers=alice_h).json()["data"][0]["id"] == bob["id"]
    assert client.get(f"{COLLAB}/users/search", params={"q": "张"}, headers=alice_h).json()["data"] == []
    assert client.get(f"{COLLAB}/users/search", headers=alice_h).json()["data"] == []
    assert client.get(f"{COLLAB}/users/search", params={"q": "E1002"}).status_code == 401

    response = client.post(
        f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"], "message": " 一起做项目 "}, headers=alice_h,
    )
    assert response.status_code == 200, response.text
    request = response.json()["data"]
    assert request["status"] == "pending"
    assert request["message"] == "一起做项目"
    assert request["from_user"]["display_name"] == "张三"
    assert request["to_user"]["display_name"] == "李四"

    # 重复请求、反向请求、加自己、加已好友都拒绝。
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h).status_code == 409
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": alice["id"]}, headers=bob_h).status_code == 409
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": alice["id"]}, headers=alice_h).status_code == 400
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": "missing-user"}, headers=alice_h).status_code == 404

    incoming = client.get(f"{COLLAB}/friend-requests", params={"direction": "incoming"}, headers=bob_h).json()["data"]
    outgoing = client.get(f"{COLLAB}/friend-requests", params={"direction": "outgoing"}, headers=alice_h).json()["data"]
    assert [item["id"] for item in incoming] == [request["id"]]
    assert [item["id"] for item in outgoing] == [request["id"]]
    assert incoming[0]["from_user"]["id"] == alice["id"]

    accepted = client.post(f"{COLLAB}/friend-requests/{request['id']}/accept", headers=bob_h)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["data"]["status"] == "accepted"
    assert client.post(f"{COLLAB}/friend-requests/{request['id']}/accept", headers=bob_h).status_code == 409

    alice_friends = client.get(f"{COLLAB}/friends", headers=alice_h).json()["data"]
    bob_friends = client.get(f"{COLLAB}/friends", headers=bob_h).json()["data"]
    assert [item["user"]["id"] for item in alice_friends] == [bob["id"]]
    assert [item["user"]["id"] for item in bob_friends] == [alice["id"]]
    assert client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h).status_code == 409

    # 审计包含申请与接受动作。
    db = _db(client)
    try:
        from app.models import AuditLog
        actions = {row.action for row in db.query(AuditLog).filter(AuditLog.target_type == "friend_request").all()}
    finally:
        db.close()
    assert {"friend.request", "friend.accept"} <= actions


def test_reject_cancel_and_permissions(client, seeded_admin):
    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "alice2", "王五", "E2001")
    carol = _create_user(client, admin, "carol", "赵六", "E2002")
    alice_h = _login(client, "alice2", "Init@12345")
    carol_h = _login(client, "carol", "Init@12345")

    # alice -> carol，carol 拒绝。
    r1 = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": carol["id"]}, headers=alice_h)
    assert r1.status_code == 200
    rid1 = r1.json()["data"]["id"]
    assert client.post(f"{COLLAB}/friend-requests/{rid1}/accept", headers=alice_h).status_code == 403
    assert client.post(f"{COLLAB}/friend-requests/{rid1}/reject", headers=carol_h).status_code == 200
    rejected = client.get(
        f"{COLLAB}/friend-requests", params={"direction": "outgoing", "status": "rejected"}, headers=alice_h,
    ).json()["data"]
    assert [item["id"] for item in rejected] == [rid1]
    assert client.post(f"{COLLAB}/friend-requests/{rid1}/accept", headers=carol_h).status_code == 409

    # 拒绝后可以再次申请；发起人可撤回，接收人不能撤回。
    r2 = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": carol["id"]}, headers=alice_h)
    assert r2.status_code == 200
    rid2 = r2.json()["data"]["id"]
    assert client.post(f"{COLLAB}/friend-requests/{rid2}/cancel", headers=carol_h).status_code == 403
    cancelled = client.post(f"{COLLAB}/friend-requests/{rid2}/cancel", headers=alice_h)
    assert cancelled.status_code == 200
    assert cancelled.json()["data"]["status"] == "cancelled"

    # 未处理列表中不应再出现已撤回申请。
    pending = client.get(f"{COLLAB}/friend-requests", headers=carol_h).json()["data"]
    assert pending == []
    assert client.get(f"{COLLAB}/friend-requests", params={"status": "bad"}, headers=carol_h).status_code == 400
    assert client.get(f"{COLLAB}/friend-requests").status_code == 401
