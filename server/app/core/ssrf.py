"""SSRF 防护：只允许访问本机或白名单内的模型端点。"""
import ipaddress
from urllib.parse import urlparse

from app.core.config import settings
from app.core.responses import BizError


def validate_internal_model_url(url: str) -> str:
    """校验模型 URL 是否为内网白名单地址，否则拒绝。"""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise BizError(400, "模型 API 地址必须是有效的 HTTP(S) 内网地址")
    if parsed.username or parsed.password:
        raise BizError(400, "模型 API 地址不能包含用户信息")
    host = parsed.hostname.strip("[]").lower()
    allowed_hosts = {item.lower() for item in settings.model_allowlist if not _is_network(item)}
    allowed_networks = [ipaddress.ip_network(item) for item in settings.model_allowlist if _is_network(item)]
    if host in allowed_hosts or host == "localhost":
        return url
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise BizError(400, "模型 API 地址仅允许 IP 或 localhost，禁止外网域名") from exc
    if address.is_loopback or any(address in network for network in allowed_networks):
        return url
    raise BizError(400, "模型 API 地址不在内网白名单内")


def _is_network(value: str) -> bool:
    """判断 IP 是否属于指定网段。"""
    return "/" in value
