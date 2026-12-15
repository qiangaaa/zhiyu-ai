"""审计 IP：经可信 nginx 反代时取真实客户端 IP，否则取直连 IP。

nginx 专项 P1-2：原来所有端点都用 `request.client.host`，容器部署下拿到的是
nginx 容器 IP，所有用户的审计 IP 都一样。这里只在直连方属于可信代理网段时
才读 X-Real-IP / X-Forwarded-For，且校验值是合法 IP，避免外部伪造。
"""
import ipaddress

from fastapi import Request

from app.core.config import settings


def _parse_trusted() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in settings.trusted_proxy_ips.split(","):
        value = item.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            # 配错的地址不等于"信任所有人"，直接忽略并保留其他条目。
            continue
    return networks


def _valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip())
        return True
    except ValueError:
        return False


def client_ip(request: Request) -> str:
    """返回用于审计的客户端 IP。"""
    peer = request.client.host if request.client else "unknown"
    try:
        trusted = any(ipaddress.ip_address(peer) in net for net in _parse_trusted())
    except ValueError:
        trusted = False
    if not trusted:
        return peer

    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip and _valid_ip(real_ip):
        return real_ip

    # XFF 可能是逗号链；nginx 追加的一跳在最右，取最右的合法 IP。
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")
    for candidate in reversed(forwarded):
        candidate = candidate.strip()
        if candidate and _valid_ip(candidate):
            return candidate
    return peer
