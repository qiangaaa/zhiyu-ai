"""HTTP-level auth acceptance tests (P0 plan T4, items T1-T9)."""
from fastapi.testclient import TestClient

LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"


def _login(client: TestClient, username="admin", password="Admin@12345", remember=False):
    return client.post(LOGIN, json={"username": username, "password": password, "remember_me": remember})


def test_t1_login_success(client, seeded_admin):
    r = _login(client)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["access_token"]
    assert data["user"]["username"] == "admin"


def test_t2_wrong_password_401(client, seeded_admin):
    r = _login(client, password="Wrong@12345")
    assert r.status_code == 401
    assert r.json()["message"] == "用户名或密码错误"


def test_t3_five_failures_lock(client, seeded_admin):
    for _ in range(4):
        assert _login(client, password="Wrong@12345").status_code == 401
    assert _login(client, password="Wrong@12345").status_code == 429
    assert _login(client).status_code == 429  # 密码正确仍应被锁定


def test_t4_success_clears_failure_counter(client, seeded_admin):
    for _ in range(2):
        _login(client, password="Wrong@12345")
    assert _login(client).status_code == 200
    assert _login(client, password="Wrong@12345").status_code == 401  # 未锁定


def test_t5_cookie_attributes(client, seeded_admin):
    r = _login(client, remember=True)
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "Path=/api/v1/auth" in cookie
    assert "SameSite=lax" in cookie
    assert "Max-Age=2592000" in cookie  # 记住我 30 天


def test_t6_refresh_rotation(client, seeded_admin):
    login = _login(client)
    old_cookie = login.headers["set-cookie"].split(";")[0]
    r = client.post(REFRESH)
    assert r.status_code == 200
    assert r.json()["data"]["access_token"]
    # 显式重放旧 cookie：必须被拒绝。
    replay = client.post(REFRESH, cookies={"zhiyu_refresh": old_cookie.split("=", 1)[1]})
    assert replay.status_code == 401


def test_t7_logout_invalidates_refresh(client, seeded_admin):
    assert _login(client).status_code == 200
    assert client.post(LOGOUT).status_code == 200
    assert client.post(REFRESH).status_code == 401


def test_t8_refresh_without_cookie_401(client, seeded_admin):
    client.cookies.clear()
    r = client.post(REFRESH)
    assert r.status_code == 401
    assert r.json()["code"] == 401


def test_t9_admin_reset_invalidates_old_sessions(client, seeded_admin):
    """Admin resets a user's password; that user's old access/refresh tokens must die."""
    reg = client.post("/api/v1/auth/register", json={
        "username": "victim", "display_name": "受害者", "password": "Victim@123",
        "employee_no": "E1001", "invite_code": __import__("app.core.config", fromlist=["settings"]).settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    assert reg.status_code == 200
    user_login = _login(client, username="victim", password="Victim@123")
    old_access = user_login.json()["data"]["access_token"]
    old_cookie = user_login.headers["set-cookie"].split(";")[0].split("=", 1)[1]

    admin_login = _login(client)
    admin_token = admin_login.json()["data"]["access_token"]
    from app.core.database import get_db
    from app.main import app
    from app.models import User
    from sqlalchemy import select
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    victim_id = db.execute(select(User).where(User.username == "victim")).scalar_one().id
    db.close()

    reset = client.post(
        f"/api/v1/admin/users/{victim_id}/reset-password",
        json={"password": "NewVictim@123"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert reset.status_code == 200

    # token_version 递增后旧访问令牌失效。
    assert client.get(ME, headers={"Authorization": f"Bearer {old_access}"}).status_code == 401
    # 旧刷新令牌已在 Redis 中吊销。
    assert client.post(REFRESH, cookies={"zhiyu_refresh": old_cookie}).status_code == 401
    # 新密码可用。
    assert _login(client, username="victim", password="NewVictim@123").status_code == 200
