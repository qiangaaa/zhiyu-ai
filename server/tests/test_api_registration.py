"""S2/G6/G9 acceptance tests: intranet fields, invite code, security-answer folding."""
from app.core.security import normalize_security_answer
from app.core.config import settings

REGISTER = "/api/v1/auth/register"
INVITE = settings.registration_invite_code or "TESTINVITECODE"


def _payload(**overrides):
    data = {
        "username": "reguser", "display_name": "注册用户", "password": "Pass@12345",
        "employee_no": "E2001", "invite_code": INVITE,
        "security_question": "你的宠物？", "security_answer": "小 白",
    }
    data.update(overrides)
    return data


def test_s2_blank_password_422(client):
    r = client.post(REGISTER, json=_payload(password="        "))
    assert r.status_code == 422


def test_s2_short_password_422(client):
    r = client.post(REGISTER, json=_payload(password="1234567"))
    assert r.status_code == 422


def test_s2_same_char_password_422(client):
    r = client.post(REGISTER, json=_payload(password="aaaaaaaa"))
    assert r.status_code == 422


def test_s2_blank_display_name_422(client):
    r = client.post(REGISTER, json=_payload(display_name="   "))
    assert r.status_code == 422


def test_s2_employee_no_too_long_422(client):
    r = client.post(REGISTER, json=_payload(employee_no="E" * 33))
    assert r.status_code == 422


def test_s2_optional_employee_no_ok(client):
    r = client.post(REGISTER, json=_payload(username="noemp", employee_no=None))
    assert r.status_code == 200


def test_g9_missing_invite_403(client):
    r = client.post(REGISTER, json=_payload(invite_code=None))
    assert r.status_code == 403
    assert "邀请码" in r.json()["message"]


def test_g9_wrong_invite_403(client):
    r = client.post(REGISTER, json=_payload(invite_code="wrong"))
    assert r.status_code == 403


def test_g9_correct_invite_200(client):
    r = client.post(REGISTER, json=_payload())
    assert r.status_code == 200


def test_g9_registration_config(client):
    r = client.get("/api/v1/auth/registration-config")
    assert r.status_code == 200
    assert r.json()["data"]["invite_required"] is True


def test_g6_no_email_in_user_out(client, seeded_admin):
    from app.main import app
    from app.core.database import get_db
    from app.models import User
    from sqlalchemy import select

    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    u = db.execute(select(User).where(User.username == "admin")).scalar_one()
    data = __import__("app.schemas.user", fromlist=["UserOut"]).UserOut.model_validate(u).model_dump()
    db.close()
    assert "email" not in data
    assert data["department"] is None and data["employee_no"] is None


def test_g6_duplicate_employee_no_409(client):
    assert client.post(REGISTER, json=_payload()).status_code == 200
    r = client.post(REGISTER, json=_payload(username="reguser2", employee_no="E2001"))
    assert r.status_code == 409


def test_security_answer_normalization():
    assert normalize_security_answer("  小  白 ") == normalize_security_answer("小白")
    assert normalize_security_answer("Hello World") == normalize_security_answer("hello world")


def test_g8_forgot_password_with_folded_answer(client):
    """Registered with '小 白'; recovering with '小白' must work (whitespace folded)."""
    assert client.post(REGISTER, json=_payload(username="recover")).status_code == 200
    r = client.post("/api/v1/auth/reset-password", json={
        "username": "recover", "security_answer": "小白",
    })
    assert r.status_code == 200
    token = r.json()["data"]["reset_token"]
    confirm = client.post("/api/v1/auth/confirm-reset", json={
        "reset_token": token, "new_password": "NewPass@123",
    })
    assert confirm.status_code == 200
