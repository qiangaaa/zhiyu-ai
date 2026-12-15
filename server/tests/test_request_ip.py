"""nginx 专项 P1-2：审计 IP 只信可信代理，且拒绝伪造头。"""
from starlette.requests import Request

from app.core.request_ip import client_ip


def _request(peer: str, headers: dict[str, str]) -> Request:
    return Request({
        "type": "http",
        "client": (peer, 4567),
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
    })


def test_trusted_proxy_uses_real_ip():
    r = _request("127.0.0.1", {"X-Real-IP": "203.0.113.9"})
    assert client_ip(r) == "203.0.113.9"


def test_untrusted_client_cannot_spoof_ip():
    r = _request("8.8.8.8", {"X-Real-IP": "203.0.113.9",
                             "X-Forwarded-For": "203.0.113.9"})
    assert client_ip(r) == "8.8.8.8"


def test_xff_rightmost_valid_ip():
    r = _request("172.18.0.10", {"X-Forwarded-For": "203.0.113.9, 198.51.100.4"})
    # 最右一跳是 nginx 追加的真实来源。
    assert client_ip(r) == "198.51.100.4"


def test_invalid_header_falls_back_to_peer():
    r = _request("127.0.0.1", {"X-Real-IP": "not-an-ip"})
    assert client_ip(r) == "127.0.0.1"
