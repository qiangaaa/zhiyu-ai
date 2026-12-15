"""数据库引擎与会话工厂：三方言共用（SQLite / PostgreSQL / 达梦）。

- SQLite：本地开发、测试、演示（默认，零外部依赖）；
- PostgreSQL：`postgresql+psycopg://`，psycopg 3，生产可选；
- 达梦：保留兼容，驱动需从 DM_HOME 安装介质获取。

除引擎/会话工厂外，还提供一层方言无关的访问助手（`connect` / `connection` /
`transaction` / `session` / `create_all` / `table_names` / `fetch_all` /
`fetch_one` / `scalar` / `execute`），三种方言共用，方言差异交给 SQLAlchemy。
"""
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import MetaData, create_engine, event, inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import NoSuchModuleError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    # SQLite 不使用自定义 schema；达梦使用 AIASSISTANT。
    """所有 ORM 模型的声明基类，携带 schema 元数据。"""
    # 只有达梦带自定义 schema；SQLite/PostgreSQL 均为 None（走默认 schema）。
    metadata = MetaData(schema=settings.db_schema)


_engine = None
_session_factory: sessionmaker[Session] | None = None


def get_engine():
    """懒创建引擎，使单元测试无需安装任何服务端驱动。"""
    global _engine
    if _engine is None:
        if settings.is_sqlite:
            _engine = create_engine(
                settings.database_url,
                connect_args={"check_same_thread": False},
                pool_pre_ping=True,
            )

            @event.listens_for(_engine, "connect")
            def _sqlite_pragmas(dbapi_connection, _connection_record):
                """SQLite 连接钩子：开启外键约束。"""
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        elif settings.is_postgres:
            try:
                _engine = create_engine(settings.database_url, pool_pre_ping=True)
            except (NoSuchModuleError, ImportError) as exc:
                raise RuntimeError(
                    "PostgreSQL 驱动未安装。请先 pip install 'psycopg[binary]'（psycopg 3）。"
                ) from exc

            # PG 的 now() 是 timestamptz，库里统一存 UTC-naive；会话时区不固定
            # 会让 server_default 随机器时区漂移（达梦 D7 同类问题）。
            if settings.pg_timezone:
                timezone = settings.pg_timezone

                @event.listens_for(_engine, "connect")
                def _pg_timezone(dbapi_connection, _connection_record):
                    cursor = dbapi_connection.cursor()
                    cursor.execute(f"SET TIME ZONE '{timezone}'")
                    cursor.close()
        else:
            # 达梦：驱动不在 PyPI，需从安装介质获取。
            try:
                _engine = create_engine(settings.database_url, pool_pre_ping=True)
            except (NoSuchModuleError, ImportError) as exc:
                raise RuntimeError(
                    "达梦驱动未安装。请先从达梦安装介质的 drivers/python 安装 dmPython 与 dmSQLAlchemy "
                    "（PyPI 上没有 sqlalchemy_dm）。"
                ) from exc
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """返回全局会话工厂，供请求依赖与后台任务共用。"""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _session_factory


def get_db():
    """FastAPI 依赖：每个请求一个 Session，结束自动关闭。"""
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 通用访问助手（SQLite 与达梦共用）
# --------------------------------------------------------------------------- #
def _bind(bind: Engine | None) -> Engine:
    """返回要用的引擎：显式传入优先，否则用应用引擎。"""
    return bind or get_engine()


def connect(bind: Engine | None = None) -> Connection:
    """打开一个连接；调用方负责关闭，推荐用 `with connection()`。"""
    return _bind(bind).connect()


@contextmanager
def connection(bind: Engine | None = None) -> Iterator[Connection]:
    """连接上下文：退出自动关闭，不提交（只读查询用这个）。"""
    conn = connect(bind)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(bind: Engine | None = None) -> Iterator[Connection]:
    """事务上下文：正常退出提交，异常回滚。"""
    with _bind(bind).begin() as conn:
        yield conn


def session(bind: Engine | None = None) -> Session:
    """打开一个 ORM 会话；调用方负责关闭。

    业务代码优先用它（或 `get_db` 依赖），裸 SQL 助手只给运维与自检用。
    """
    if bind is None:
        return get_session_factory()()
    return sessionmaker(bind=bind, expire_on_commit=False)()


def create_all(tables: list | None = None, bind: Engine | None = None) -> None:
    """按 ORM 元数据建表（幂等，重复调用不报错）。

    仅用于开发自检与测试；生产建表走 Alembic 迁移（`scripts/init_db.py`）。
    """
    Base.metadata.create_all(bind=_bind(bind), tables=tables)


def table_names(bind: Engine | None = None, schema: str | None = None) -> list[str]:
    """列出库内实际表名（走 SQLAlchemy inspector，方言无关）。"""
    return sorted(inspect(_bind(bind)).get_table_names(schema=schema))


def fetch_all(
    sql: str, params: dict[str, Any] | None = None, bind: Engine | None = None
) -> list[dict[str, Any]]:
    """执行查询并返回全部行（每行一个 dict）。"""
    with connection(bind) as conn:
        return [dict(row) for row in conn.execute(text(sql), params or {}).mappings().all()]


def fetch_one(
    sql: str, params: dict[str, Any] | None = None, bind: Engine | None = None
) -> dict[str, Any] | None:
    """执行查询并返回首行（dict），无结果返回 None。"""
    with connection(bind) as conn:
        row = conn.execute(text(sql), params or {}).mappings().first()
    return dict(row) if row is not None else None


def scalar(sql: str, params: dict[str, Any] | None = None, bind: Engine | None = None) -> Any:
    """执行查询并返回首行首列（计数、存在性判断用）。"""
    with connection(bind) as conn:
        return conn.execute(text(sql), params or {}).scalar()


def execute(sql: str, params: dict[str, Any] | None = None, bind: Engine | None = None) -> int:
    """执行写语句（INSERT/UPDATE/DELETE/DDL）并提交，返回影响行数。

    **会提交事务**。业务代码应优先用 ORM 会话（`session()` / `get_db`），
    这里只给运维、自检与一次性数据修复用。
    """
    with transaction(bind) as conn:
        result = conn.execute(text(sql), params or {})
        return int(result.rowcount or 0)
