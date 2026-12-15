"""C3 follow-up: NAT tolerance + per-account enumeration guard."""
from app.core.config import settings  # noqa: F401 保留配置导入


def _secq(client, username):
    return client.post("/api/v1/auth/security-question", json={"username": username})


def test_nat_shared_ip_does_not_starve_users(client):
    """25 different usernames from one IP must not hit the old 20/hour IP cap."""
    for i in range(25):
        r = _secq(client, f"nonexistent_{i}")
        assert r.status_code == 404, f"user {i} got {r.status_code}: {r.text}"


def test_same_account_enumeration_blocked(client):
    """10 lookups of one username are allowed; the 11th is throttled."""
    for i in range(10):
        assert _secq(client, "probe_user").status_code == 404
    r = _secq(client, "probe_user")
    assert r.status_code == 429
    assert "频繁" in r.json()["message"]
