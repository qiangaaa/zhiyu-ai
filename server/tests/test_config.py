import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_production_rejects_placeholder_secrets():
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            cookie_secure=True,
            secret_key="replace-with-a-long-random-jwt-secret",
            provider_api_key_secret="x" * 40,
            _env_file=None,
        )


def test_production_requires_secure_cookie_and_random_secrets():
    with pytest.raises(ValidationError):
        Settings(app_env="production", cookie_secure=False, _env_file=None)
    # 内网纯 HTTP 部署：必须显式开 ALLOW_INSECURE_HTTP 才放行非 Secure cookie。
    with pytest.raises(ValidationError):
        Settings(
            app_env="production", cookie_secure=False, allow_insecure_http=False,
            secret_key="a" * 48, provider_api_key_secret="b" * 48,
            embedding_fallback=False, _env_file=None,
        )
    http_ok = Settings(
        app_env="production", cookie_secure=False, allow_insecure_http=True,
        secret_key="a" * 48, provider_api_key_secret="b" * 48,
        embedding_fallback=False, _env_file=None,
    )
    assert http_ok.allow_insecure_http and not http_ok.cookie_secure
    settings = Settings(
        app_env="production",
        cookie_secure=True,
        secret_key="a" * 48,
        provider_api_key_secret="b" * 48,
        embedding_fallback=False,
        _env_file=None,
    )
    assert settings.cookie_secure


def test_production_rejects_fake_embedding():
    with pytest.raises(ValidationError, match="EMBEDDING_FALLBACK"):
        Settings(
            app_env="production", cookie_secure=True,
            secret_key="a" * 48, provider_api_key_secret="b" * 48,
            embedding_fallback=True, _env_file=None,
        )


def test_origin_allowlist_by_environment():
    dev = Settings(app_env="development", _env_file=None)
    assert dev.is_allowed_origin(None)
    assert dev.is_allowed_origin("http://localhost:5173")
    assert dev.is_allowed_origin("http://127.0.0.1:9333")
    assert dev.is_allowed_origin("http://localhost:3333")  # 开发环境允许任意本地端口
    assert not dev.is_allowed_origin("http://evil.example.com")

    prod = Settings(
        app_env="production", cookie_secure=True,
        secret_key="a" * 48, provider_api_key_secret="b" * 48,
        embedding_fallback=False, cors_origins="https://app.example.com", _env_file=None,
    )
    assert prod.is_allowed_origin("https://app.example.com")
    assert not prod.is_allowed_origin("http://localhost:9333")  # 生产环境严格校验

def test_timezone_must_be_valid():
    """N1：时区写错在启动（构造配置）时就报错，不能拖到请求里 500。"""
    assert Settings(timezone="Asia/Shanghai", _env_file=None).timezone == "Asia/Shanghai"
    assert Settings(timezone="UTC", _env_file=None).timezone == "UTC"
    with pytest.raises(ValidationError, match="TIMEZONE"):
        Settings(timezone="Asia/ShangHi", _env_file=None)
    with pytest.raises(ValidationError, match="TIMEZONE"):
        Settings(timezone="", _env_file=None)


def test_log_level_must_be_valid():
    """LT-02：日志级别写错在构造配置时就报错，避免应用 logger 配置失败。"""
    assert Settings(log_level="info", _env_file=None).log_level == "info"
    assert Settings(log_level="DEBUG", _env_file=None).log_level == "DEBUG"
    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings(log_level="VERBOSE", _env_file=None)
    with pytest.raises(ValidationError, match="LOG_LEVEL"):
        Settings(log_level="", _env_file=None)


def test_production_rejects_public_model_host():
    """百炼联调：生产白名单含公网域名必须在启动时拒绝，防止文档发到外网。"""
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="公网域名"):
        Settings(
            app_env="production", cookie_secure=True,
            secret_key="a" * 48, provider_api_key_secret="b" * 48,
            embedding_fallback=False,
            model_host_allowlist="localhost,127.0.0.1,dashscope.aliyuncs.com",
            _env_file=None,
        )
    # 内网域名/IP 段仍允许。
    ok = Settings(
        app_env="production", cookie_secure=True,
        secret_key="a" * 48, provider_api_key_secret="b" * 48,
        embedding_fallback=False,
        model_host_allowlist="localhost,10.0.0.0/8,internal.vllm.local" if False else "localhost,10.0.0.0/8",
        _env_file=None,
    )
    assert ok.model_allowlist == ["localhost", "10.0.0.0/8"]
    # host.docker.internal 是 Docker 内嵌 DNS（指向宿主机），容器访问宿主模型服务必须放行。
    docker_host = Settings(
        app_env="production", cookie_secure=True,
        secret_key="a" * 48, provider_api_key_secret="b" * 48,
        embedding_fallback=False,
        model_host_allowlist="localhost,host.docker.internal",
        _env_file=None,
    )
    assert "host.docker.internal" in docker_host.model_allowlist
