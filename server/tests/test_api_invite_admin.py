"""Part A/B + C1/C2: invite codes, admin user creation, password strength, employee_no."""
import io  # noqa: F401 与其他 API 测试模块保持一致

from app.core.config import settings

INVITES = "/api/v1/admin/invites"
REG_SETTINGS = "/api/v1/admin/registration-settings"
ADMIN_USERS = "/api/v1/admin/users"


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _admin_headers(client, seeded_admin):
    return _login(client, seeded_admin["username"], seeded_admin["password"])


def _register(client, username, invite_code=None):
    body = {
        "username": username, "display_name": username, "password": "Good@12345",
        "security_question": "测试", "security_answer": "答案",
    }
    if invite_code is not None:
        body["invite_code"] = invite_code
    return client.post("/api/v1/auth/register", json=body)


# ---------- C1：找回密码必须校验密码强度 ----------

def test_c1_confirm_reset_rejects_weak_password(client, seeded_admin):
    q = client.post("/api/v1/auth/security-question", json={"username": seeded_admin["username"]})
    assert q.status_code == 200
    r = client.post("/api/v1/auth/reset-password", json={
        "username": seeded_admin["username"], "security_answer": "测试答案",
    })
    assert r.status_code == 200
    token = r.json()["data"]["reset_token"]
    # 8 个空格此前可绕过，现在必须 422
    bad = client.post("/api/v1/auth/confirm-reset", json={
        "reset_token": token, "new_password": "        ",
    })
    assert bad.status_code == 422


# ---------- C2：PATCH 重复工号应返回 409 ----------

def test_c2_patch_duplicate_employee_no_409(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    a = client.post(ADMIN_USERS, json={"username": "emp_a", "display_name": "A", "employee_no": "E1", "password": "Init@12345"}, headers=h)
    b = client.post(ADMIN_USERS, json={"username": "emp_b", "display_name": "B", "employee_no": "E2", "password": "Init@12345"}, headers=h)
    assert a.status_code == 200 and b.status_code == 200, (a.text, b.text)
    bid = b.json()["data"]["user"]["id"]
    r = client.patch(f"{ADMIN_USERS}/{bid}", json={"employee_no": "E1"}, headers=h)
    assert r.status_code == 409


# ---------- Part B：管理员创建用户 ----------

def test_b_admin_create_user_with_generated_password(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    r = client.post(ADMIN_USERS, json={
        "username": "zhangwei", "display_name": "张伟", "department": "研发部",
    }, headers=h)
    assert r.status_code == 200, r.text
    pwd = r.json()["data"]["initial_password"]
    assert len(pwd) >= 12
    # 生成的密码必须能实际登录
    assert client.post("/api/v1/auth/login", json={"username": "zhangwei", "password": pwd}).status_code == 200


def test_b_admin_create_user_with_explicit_password(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    r = client.post(ADMIN_USERS, json={
        "username": "lisi", "display_name": "李四", "password": "Manual@123",
    }, headers=h)
    assert r.status_code == 200
    assert "initial_password" not in r.json()["data"]
    assert client.post("/api/v1/auth/login", json={"username": "lisi", "password": "Manual@123"}).status_code == 200


def test_b_admin_create_duplicate_username_409(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    client.post(ADMIN_USERS, json={"username": "dupuser", "display_name": "D", "password": "Init@12345"}, headers=h)
    r = client.post(ADMIN_USERS, json={"username": "dupuser", "display_name": "D2", "password": "Init@12345"}, headers=h)
    assert r.status_code == 409


def test_b_admin_create_weak_password_422(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    r = client.post(ADMIN_USERS, json={"username": "weakpwd", "display_name": "W", "password": "        "}, headers=h)
    assert r.status_code == 422


def test_b_member_cannot_create_user(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    client.post(ADMIN_USERS, json={"username": "plainm", "display_name": "M", "password": "Init@12345"}, headers=h)
    mh = _login(client, "plainm", "Init@12345")
    r = client.post(ADMIN_USERS, json={"username": "hacker", "display_name": "H", "password": "Init@12345"}, headers=mh)
    assert r.status_code == 403


# ---------- Part A：邀请码 ----------

def test_a_invite_one_time_code(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    r = client.post(INVITES, json={"note": "测试", "max_uses": 1}, headers=h)
    assert r.status_code == 200, r.text
    code = r.json()["data"]["code"]
    assert len(code) >= 8
    # 列表不得泄露明文
    listing = client.get(INVITES, headers=h).json()["data"]
    assert all("code" not in item for item in listing)
    assert any(item["code_hint"] == code[:4] for item in listing)

    assert _register(client, "invitee1", code).status_code == 200
    # 一次性码二次使用应返回 403
    second = _register(client, "invitee2", code)
    assert second.status_code == 403
    assert "邀请码" in second.json()["message"]


def test_a_disabled_invite_rejected(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    r = client.post(INVITES, json={"max_uses": 5}, headers=h).json()["data"]
    invite_id, code = r["id"], r["code"]
    assert client.patch(f"{INVITES}/{invite_id}", json={"disabled": True}, headers=h).status_code == 200
    assert _register(client, "disableduser", code).status_code == 403


def test_a_require_invite_toggle(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    # 默认：.env 有邀请码，故 require_invite 为真
    cfg = client.get(REG_SETTINGS, headers=h).json()["data"]
    assert cfg["require_invite"] is True
    # 关闭邀请码要求后，无码也可注册
    assert client.patch(REG_SETTINGS, json={"require_invite": False}, headers=h).status_code == 200
    assert _register(client, "nocodeuser").status_code == 200
    # 恢复设置
    client.patch(REG_SETTINGS, json={"require_invite": True}, headers=h)


def test_a_env_master_code_works(client, seeded_admin):
    """The .env master code is an emergency channel and is not counted."""
    master = settings.registration_invite_code
    assert master  # 测试环境已配置
    assert _register(client, "mastercode1", master).status_code == 200


def test_a_invite_expiry(client, seeded_admin):
    h = _admin_headers(client, seeded_admin)
    # expires_in_days 最小为 1，直接改库模拟过期
    r = client.post(INVITES, json={"max_uses": 3, "expires_in_days": 1}, headers=h).json()["data"]
    code = r["code"]
    # 通过应用会话手动令其过期
    from app.core.database import get_db
    from app.main import app
    from app.models import RegistrationInvite
    from datetime import UTC, datetime, timedelta

    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        from sqlalchemy import select
        inv = db.execute(select(RegistrationInvite).where(RegistrationInvite.code_hint == code[:4])).scalars().first()
        inv.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        db.commit()
    finally:
        db.close()
    assert _register(client, "expireduser", code).status_code == 403


def test_a_master_code_reported_separately(client, seeded_admin):
    """Regression: DB invites=0 but .env master code exists must not look unusable."""
    h = _admin_headers(client, seeded_admin)
    cfg = client.get(REG_SETTINGS, headers=h).json()["data"]
    assert cfg["active_invite_count"] == 0
    assert cfg["master_code_configured"] is True
    # 主码仍可用于注册
    assert _register(client, "masteronly", settings.registration_invite_code).status_code == 200
