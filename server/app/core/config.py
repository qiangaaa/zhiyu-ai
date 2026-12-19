"""全局配置：数据库、Redis、CORS、注册策略与嵌入模型。"""
import ipaddress
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# 离线假向量的默认维度；真实嵌入模型需按自身维度配置 EMBEDDING_DIM。
DEFAULT_EMBEDDING_DIM = 1024


class Settings(BaseSettings):
    """应用配置模型，从环境变量与 .env 读取。"""
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    secret_key: str = "development-only-change-me"
    provider_api_key_secret: str = "development-only-change-me"
    access_token_ttl_min: int = 15
    refresh_token_ttl_days_active: int = 1
    refresh_token_ttl_days_remember: int = 30
    cookie_secure: bool = False
    # 内网 HTTP 部署专用：nginx 只开 80、没有证书时，浏览器不会在 HTTP 下回传
    # Secure cookie，refresh 会失败导致反复掉登录。显式开启本开关才允许生产用
    # 非 Secure cookie；默认 false，即生产仍强制 HTTPS，不放松默认安全。
    allow_insecure_http: bool = False
    cookie_name: str = "zhiyu_refresh"
    cookie_path: str = "/api/v1/auth"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    allow_self_registration: bool = True
    registration_invite_code: str = ""
    register_limit_per_ip_hour: int = 10
    register_limit_global_hour: int = 100
    # 展示与统计口径时区。数据库里的时间统一存 UTC-naive，
    # 统计边界与注入给模型的"当前时间"都按此时区换算（P3 S1）。
    timezone: str = "Asia/Shanghai"
    # 应用 logger（zhiyu.*）级别。uvicorn 只配自己的 logger，应用 info 日志
    # 默认无处可去；这里显式设置，让上下文预算裁剪等 info 事件可观测。
    log_level: str = "INFO"

    # 数据库方言由 URL 前缀决定，不用额外开关：
    #   sqlite:///...                     本地开发/测试/演示（默认，零外部依赖）
    #   postgresql+psycopg://...          PostgreSQL（目标环境）
    #   dm+dmPython://...                 达梦（保留兼容，驱动需从 DM_HOME 安装介质获取）
    # 默认必须是 SQLite：若写达梦，新机 cp .env.example .env 后启动会连一个不存在的
    # 达梦实例、且缺驱动，部署第一步就失败（PG 适配审查 P1-1）。
    database_url: str = "sqlite:///./app-data/zhiyu.db"
    # dm_schema 只对达梦生效；SQLite 与 PostgreSQL 都用各自默认 schema。
    dm_schema: str = "AIASSISTANT"
    # PostgreSQL 会话时区。库里统一存 UTC-naive，PG 的 now() 是 timestamptz，
    # 会话时区非 UTC 会让 server_default 落库时偏几个时区（达梦 D7 同类问题）。
    pg_timezone: str = "UTC"
    redis_url: str = "redis://localhost:6379/0"

    vllm_base_url: str = "http://host.docker.internal:10086/v1"
    ollama_base_url: str = "http://ollama:11434/v1"
    xinference_base_url: str = "http://xinference:9997/v1"
    embedding_base_url: str = "http://host.docker.internal:10086/v1"
    embedding_model_name: str = "configure-in-p1"
    # 默认维度仅为离线假向量的约定值；接入真实模型时应按该模型的实际维度
    # 通过 EMBEDDING_DIM 显式配置，避免把默认值误当成模型能力。
    embedding_dim: int = DEFAULT_EMBEDDING_DIM
    # 嵌入端点鉴权：内网模型留空；百炼等公网联调填 sk-xxx（交付前必须删除）。
    embedding_api_key: str = ""
    # 单批文本条数：不同供应商上限不同（DashScope 常见 10~25），
    # 过大会直接 400，因此做成配置而不是写死 32。
    embed_batch: int = 10
    # 流式对话是否请求 usage；不兼容 stream_options 的供应商可关闭。
    chat_stream_usage: bool = True
    # P1：上传文件存放在 <项目>/app-data/uploads，由
    # 本文件位置推导，避免默认路径写死盘符。
    upload_dir: str = str(Path(__file__).resolve().parents[3] / "app-data" / "uploads")
    # 对话附件：预算/分片窗口/图片压缩/通读批次由部署环境按模型窗口与成本调整；
    # 默认值保持既有行为不变。attachment_limits.py 在启动时读取这些配置。
    attachment_max_bytes: int = 20 * 1024 * 1024
    attachment_max_files_per_message: int = 5
    attachment_max_extracted_chars: int = 12000
    attachment_max_context_chars: int = 24000
    attachment_pending_ttl_hours: int = 24
    attachment_max_indexed_chars: int = 200000
    attachment_chunk_chars: int = 900
    attachment_chunk_overlap: int = 120
    attachment_max_chunks: int = 240
    attachment_max_indexed_chunks: int = 2000
    attachment_context_budget_tokens: int = 12000
    attachment_history_summary_chars: int = 400
    attachment_full_read_batch_tokens: int = 6000
    attachment_full_read_max_batches: int = 20
    attachment_image_model_max_side: int = 1568
    attachment_image_model_target_bytes: int = 1500000
    # 未配置真实嵌入端点时使用确定性的
    # 假向量提供者，便于离线跑通全链路。生产环境严禁开启。
    embedding_fallback: bool = True
    model_host_allowlist: str = "localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    # S1 混合检索：出问题可一键回退纯向量（默认关闭，显式开启才生效）。
    hybrid_enabled: bool = False
    # D2：RRF 两路权重，dense 默认 0.7 / keyword 0.3，抑制泛化词噪声。
    retrieval_dense_weight: float = 0.7
    retrieval_keyword_weight: float = 0.3
    retrieval_dense_top_k: int = 20
    retrieval_keyword_top_k: int = 20
    retrieval_final_top_k: int = 6
    # S3 阈值拒答：0=关闭（默认，不改变现有行为）；>0 时最高 dense 余弦分低于它就拒答。
    # 阈值必须用评测集标定，不要拍脑袋（专项方案 S3）。判定用 dense_score，
    # 因为 hybrid 的 RRF 分数无上限、不可比。
    retrieval_min_score: float = 0.0
    # rerank：走 Xinference/TEI 的 /v1/rerank，OpenAI 兼容端不提供。
    rerank_enabled: bool = False
    rerank_base_url: str = "http://127.0.0.1:9997/v1"
    rerank_model_name: str = "bge-reranker-v2-m3"
    rerank_timeout_seconds: float = 3.0
    # D2 第二阶段：查询改写 + 元数据加权（纯规则，不调模型，无外部依赖）。
    # 关闭后完全回到「原样查询 + 纯 RRF 排序」，用于对比收益与线上止血。
    retrieval_rewrite_enabled: bool = True
    retrieval_meta_weight_enabled: bool = True
    # 阶段词加权：**默认只做负向排除，不做正向加分**。评测证据（62 题）：
    # 正向加分会把「P1方案/P1-测试计划」这类宽泛文档顶到 top1，而真正答问的
    # 文档名往往不带阶段词（F07、N02-N04 因此回退），所以默认 0；
    # 文档命名严格规范（文件名必带阶段号）的库可自行调大。
    retrieval_meta_stage_boost: float = 0.0
    retrieval_meta_stage_family_boost: float = 0.0
    # 阶段冲突降权：查询带阶段词、文档名是另一阶段时降权（D2 的核心收益，
    # 默认开）。只降权不过滤，被降权的切片仍在候选池里。
    retrieval_meta_stage_conflict: float = 0.4
    # 查询实词命中文件名时的轻度加权系数（按命中比例线性叠加）。
    retrieval_meta_name_boost: float = 0.3
    # 法规/手册精确引用：书名命中与“第X条”命中分别加权；两个信号都命中时
    # 倍率叠加。默认开启（1.0 / 0.8），不依赖 rerank 模型也能纠正书名与条文。
    retrieval_meta_book_boost: float = 1.0
    retrieval_meta_article_boost: float = 0.8

    # 通用对话的单位知识：规则命中零额外请求；向量兜底阈值需按内部库自行标定。
    general_kb_enabled: bool = True
    general_kb_route_threshold: float = 0.55
    general_kb_top_k: int = 4
    # 0=不做分数拒答；内部库的分数分布与开发库不同，不要照搬 0.48。
    general_kb_min_score: float = 0.0
    # 通用会话 compact 的 token 触发阈值（与条数触发取或）。
    general_compact_token_threshold: int = 16384

    # nginx 专项 P1-2：只有来自可信代理的请求才读 X-Real-IP / X-Forwarded-For。
    # 默认只放行 Docker 默认网桥（172.16/12）与本机；若 compose 用了自定义网段，
    # 或 API 端口直接对外，必须在 .env 里按实际网段显式覆盖（不要照搬全部 RFC1918）。
    trusted_proxy_ips: str = "127.0.0.1,172.16.0.0/12"

    @model_validator(mode="after")
    def validate_timezone(self):
        """时区写错必须在启动时就报错。

        否则填错（如 Asia/ShangHi）时启动正常，第一次打开首页或发消息
        才在请求里抛 ZoneInfoNotFoundError → 500，排查成本高。
        """
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise ValueError(f"TIMEZONE 不是合法时区：{self.timezone}") from exc
        if self.log_level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"LOG_LEVEL 不是合法日志级别：{self.log_level}")
        # PG_TIMEZONE 会被拼进 SET TIME ZONE，必须先校验格式避免引号注入/启动失败。
        # 统一用 UTF 等合法时区名；ZoneInfo 能识别的名字都含 -/A-Za-z_+ 和数字。
        tz = self.pg_timezone.strip()
        if tz and not re.fullmatch(r"[A-Za-z0-9_/+:-]+", tz):
            raise ValueError(f"PG_TIMEZONE 含非法字符：{tz}")
        return self

    @model_validator(mode="after")
    def validate_production_security(self):
        if self.app_env == "production":
            if not self.cookie_secure:
                if not self.allow_insecure_http:
                    raise ValueError(
                        "COOKIE_SECURE must be true in production; "
                        "若为内网纯 HTTP 部署（nginx 仅 80），须显式设 ALLOW_INSECURE_HTTP=true"
                    )
                logging.getLogger("zhiyu.config").warning(
                    "ALLOW_INSECURE_HTTP=true：生产使用非 Secure cookie，仅限内网 HTTP；"
                    "启用 HTTPS 后应改回 COOKIE_SECURE=true 并关闭本开关"
                )
            for name, value in (("SECRET_KEY", self.secret_key), ("PROVIDER_API_KEY_SECRET", self.provider_api_key_secret)):
                if value.startswith(("development-only", "replace-with")) or len(value) < 32:
                    raise ValueError(f"{name} must be replaced with a random value of at least 32 characters")
            if self.embedding_fallback:
                raise ValueError("EMBEDDING_FALLBACK must be false in production; configure a real embedding endpoint")
            # 联调期可临时放行公网域名；生产环境必须清除，防止文档正文发到外网。
            for item in self.model_allowlist:
                candidate = item.strip()
                if not candidate or "/" in candidate:  # 网段写法（含 CIDR）
                    continue
                if candidate.lower() in {"localhost", "::1", "host.docker.internal"}:
                    # host.docker.internal 是 Docker 内嵌 DNS，解析到宿主机，
                    # 容器内访问宿主模型服务必须用它；不是公网域名。
                    continue
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    raise ValueError(
                        f"生产环境禁止模型白名单含公网域名：{candidate}；"
                        "联调用的百炼域名必须在交付前移除"
                    ) from None
        elif self.secret_key.startswith("development-only") or self.provider_api_key_secret.startswith("development-only"):
            logging.getLogger("zhiyu.config").warning(
                "SECRET_KEY/PROVIDER_API_KEY_SECRET 仍为默认值，仅限本机演示；部署到内网前必须替换"
            )
        return self

    @property
    def db_backend(self) -> str:
        return make_url(self.database_url).get_backend_name()

    @property
    def is_sqlite(self) -> bool:
        return self.db_backend == "sqlite"

    @property
    def is_postgres(self) -> bool:
        """URL 形如 postgresql+psycopg:// 或 postgresql://。"""
        return self.db_backend == "postgresql"

    @property
    def is_dm(self) -> bool:
        return self.db_backend == "dm"

    @property
    def db_schema(self) -> str | None:
        """只有达梦用自定义 schema；SQLite/PostgreSQL 都用默认 schema。

        PostgreSQL 用 public（SQLAlchemy 传 None 即走默认 search_path），
        不复用 dm_schema，否则会在 PG 里凭空建一个 AIASSISTANT schema。
        """
        return self.dm_schema if self.is_dm else None

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def is_allowed_origin(self, origin: str | None) -> bool:
        """Local-only origins are accepted in dev/test; production uses the strict allowlist."""
        if not origin:
            return True  # 非浏览器客户端（curl、脚本）不发送 Origin 头。
        if origin in self.cors_origin_list:
            return True
        if self.app_env == "production":
            return False
        host = (urlsplit(origin).hostname or "").lower()
        return host in {"localhost", "127.0.0.1", "::1"}

    @property
    def model_allowlist(self) -> list[str]:
        return [item.strip() for item in self.model_host_allowlist.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
