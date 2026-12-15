"""协作好友申请：搜索、发送、列表、接受/拒绝/撤回、好友列表。"""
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


def _db(client):
    """取得当前测试客户端的数据库会话。"""
    gen = client.app.dependency_overrides[get_db]()
    return next(gen)


def test_search_and_friend_request_lifecycle(client, seeded_admin):
    """搜索、发送申请、接受与好友列表完整流程。"""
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
    # 附言超长由 Pydantic 拒绝。
    assert client.post(
        f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"], "message": "长" * 201}, headers=alice_h,
    ).status_code == 422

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
        audit_rows = db.query(AuditLog).filter(AuditLog.target_type == "friend_request").all()
        actions = {row.action for row in audit_rows}
        request_audit = next(row for row in audit_rows if row.action == "friend.request")
        assert request_audit.target_id == request["id"]
    finally:
        db.close()
    assert {"friend.request", "friend.accept"} <= actions


def test_reject_cancel_and_permissions(client, seeded_admin):
    """拒绝、再次申请、撤回和越权校验。"""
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
    # 非接收人不能拒绝。
    assert client.post(f"{COLLAB}/friend-requests/{rid1}/reject", headers=alice_h).status_code == 403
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


def test_search_excludes_disabled_and_system_accounts(client, seeded_admin):
    """搜索排除停用账号和系统账号。"""
    admin = _admin_headers(client, seeded_admin)
    alice = _create_user(client, admin, "search_alice", "搜索甲", "E2101")
    alice_h = _login(client, "search_alice", "Init@12345")

    disabled = client.post(ADMIN_USERS, json={
        "username": "search_disabled", "display_name": "停用同事",
        "employee_no": "E2102", "password": "Init@12345", "status": "disabled",
    }, headers=admin)
    assert disabled.status_code == 200, disabled.text
    assert client.get(f"{COLLAB}/users/search", params={"q": "停用"}, headers=alice_h).json()["data"] == []

    db = _db(client)
    try:
        from app.models import User
        db.add(User(
            id="sys-search-test", username="sys_search_test", display_name="系统搜索账号",
            password_hash="!disabled!", role="system", status="active",
        ))
        db.commit()
    finally:
        db.close()
    assert client.get(f"{COLLAB}/users/search", params={"q": "系统搜索"}, headers=alice_h).json()["data"] == []
    assert alice["id"] != "sys-search-test"


def test_admin_delete_user_cleans_collab_relations(client, seeded_admin):
    """管理员删除用户时清理协作关系表。"""
    admin = _admin_headers(client, seeded_admin)
    alice = _create_user(client, admin, "delrel_alice", "删关系甲", "E2201")
    bob = _create_user(client, admin, "delrel_bob", "删关系乙", "E2202")
    alice_h = _login(client, "delrel_alice", "Init@12345")
    bob_h = _login(client, "delrel_bob", "Init@12345")

    sent = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h)
    assert sent.status_code == 200
    assert client.post(f"{COLLAB}/friend-requests/{sent.json()['data']['id']}/accept", headers=bob_h).status_code == 200
    assert client.post(f"{COLLAB}/blocks", json={"user_id": bob["id"]}, headers=alice_h).status_code == 200

    deleted = client.delete(f"{ADMIN_USERS}/{bob['id']}", headers=admin)
    assert deleted.status_code == 200, deleted.text

    db = _db(client)
    try:
        from app.models import FriendRequest, Friendship, UserBlock
        assert db.query(FriendRequest).filter(
            (FriendRequest.from_user_id == bob["id"]) | (FriendRequest.to_user_id == bob["id"])
        ).count() == 0
        assert db.query(Friendship).filter(
            (Friendship.user_a_id == bob["id"]) | (Friendship.user_b_id == bob["id"])
        ).count() == 0
        assert db.query(UserBlock).filter(
            (UserBlock.blocker_id == bob["id"]) | (UserBlock.blocked_id == bob["id"])
        ).count() == 0
    finally:
        db.close()
    assert alice["id"] != bob["id"]


def test_concurrent_duplicate_requests_only_one_pending(client, seeded_admin):
    """并发重复申请只会产生一条 pending。"""
    from concurrent.futures import ThreadPoolExecutor

    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "race_alice", "并发甲", "E2301")
    bob = _create_user(client, admin, "race_bob", "并发乙", "E2302")
    alice_h = _login(client, "race_alice", "Init@12345")

    def send(_index: int):
        """并发发送好友申请。"""
        return client.post(
            f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(send, range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409], [
        response.text for response in responses
    ]
    outgoing = client.get(
        f"{COLLAB}/friend-requests", params={"direction": "outgoing"}, headers=alice_h,
    ).json()["data"]
    assert len(outgoing) == 1


def test_concurrent_accept_returns_conflict(client, seeded_admin):
    """并发接受同一申请只有一个成功。"""
    from concurrent.futures import ThreadPoolExecutor

    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "race2_alice", "并发丙", "E2401")
    bob = _create_user(client, admin, "race2_bob", "并发丁", "E2402")
    alice_h = _login(client, "race2_alice", "Init@12345")
    bob_h = _login(client, "race2_bob", "Init@12345")
    sent = client.post(f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h)
    assert sent.status_code == 200
    request_id = sent.json()["data"]["id"]

    def accept(_index: int):
        """并发接受好友申请。"""
        return client.post(f"{COLLAB}/friend-requests/{request_id}/accept", headers=bob_h)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(accept, range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409], [
        response.text for response in responses
    ]


def test_friend_request_daily_rate_limit(client, seeded_admin):
    """好友申请达到每日 20 次后返回 429。"""
    admin = _admin_headers(client, seeded_admin)
    _create_user(client, admin, "limit_alice", "限流甲", "E2501")
    bob = _create_user(client, admin, "limit_bob", "限流乙", "E2502")
    alice_h = _login(client, "limit_alice", "Init@12345")

    for _ in range(20):
        response = client.post(
            f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h,
        )
        assert response.status_code in {200, 409}
        assert response.status_code != 429
    limited = client.post(
        f"{COLLAB}/friend-requests", json={"to_user_id": bob["id"]}, headers=alice_h,
    )
    assert limited.status_code == 429
