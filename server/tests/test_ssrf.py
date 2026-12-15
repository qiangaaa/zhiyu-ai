import pytest

from app.core.responses import BizError
from app.core.ssrf import validate_internal_model_url


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:10086/v1",
    "http://localhost:11434/v1",
    "http://10.0.0.8/v1",
    "http://172.16.2.3/v1",
    "http://192.168.1.20/v1",
])
def test_internal_urls_are_allowed(url):
    assert validate_internal_model_url(url) == url


@pytest.mark.parametrize("url", [
    "http://8.8.8.8/v1",
    "https://example.com/v1",
    "ftp://127.0.0.1/v1",
    "http://user:pass@127.0.0.1/v1",
])
def test_public_or_invalid_urls_are_rejected(url):
    with pytest.raises(BizError):
        validate_internal_model_url(url)


def test_configured_external_domain_is_allowed(monkeypatch):
    """文档承诺：外网域名加入 MODEL_HOST_ALLOWLIST 后可放行，无需改代码。"""
    from app.core.config import settings

    monkeypatch.setattr(
        settings, "model_host_allowlist",
        "localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,api.moonshot.cn",
    )
    url = "https://api.moonshot.cn/v1"
    assert validate_internal_model_url(url) == url

    # 未在白名单里的外网域名仍拒绝，证明不是整体放开。
    with pytest.raises(BizError):
        validate_internal_model_url("https://api.unlisted.example.com/v1")
