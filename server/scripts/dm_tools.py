"""数据库只读运维工具（达梦 / SQLite 通用）。

给「库还没起、先把操作写好」的场景用：连接测试、列库表、看表结构、计数、
`now()` 时区语义探测。**只执行查询，不做任何写操作**；表名先在库内解析存在性，
再做标识符引用，避免手输名称造成注入或误操作。

命令行：

    python scripts/dm_tools.py ping
    python scripts/dm_tools.py tables
    python scripts/dm_tools.py describe users
    python scripts/dm_tools.py count users
    python scripts/dm_tools.py now
    # 通用参数：--url <连接串>  --schema <schema>  --json

也可以当模块用：

    from scripts.dm_tools import create, list_tables, describe_table, count_rows

达梦相关的系统视图（`ALL_TABLES` / `ALL_TAB_COLUMNS` / `DUAL`）均按达梦惯例编写，
并保留 `USER_*` 与 `information_schema` 回退；**实机接通后需复跑确认**（见 docs/09）。
"""
import argparse
import importlib.util
import json
import socket
import sys
import time
from datetime import UTC, datetime
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

# 允许从 server/ 目录直接运行脚本时导入 app 包。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine, make_url  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from app.core.config import settings  # noqa: E402

DEFAULT_TCP_TIMEOUT = 3.0


# --------------------------------------------------------------------------- #
# 连接
# --------------------------------------------------------------------------- #
def resolve_url(url: str | None = None) -> str:
    """返回要用的连接串：显式传入优先，否则取配置。"""
    return url or settings.database_url


def mask_url(url: str) -> str:
    """隐去口令，只保留后端与主机端口，便于贴到工单里。"""
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 连接串本身不合法时原样返回
        return url
    if parsed.password is None:
        return url
    return str(parsed.set(password="***"))


def endpoint_of(url: str) -> tuple[str | None, int | None]:
    """从连接串取主机与端口；SQLite 返回 (None, None)。"""
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001
        return None, None
    return parsed.host, parsed.port


def tcp_probe(host: str | None, port: int | None, timeout: float = DEFAULT_TCP_TIMEOUT) -> bool:
    """先做 TCP 连通性探测：驱动连不上时能给出明确的「网络不可达」，而不是干等。"""
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _importable(module: str) -> bool:
    """判断模块是否可导入（不真正执行导入）。"""
    return importlib.util.find_spec(module) is not None


def dm_dialect_registered() -> bool:
    """判断达梦 SQLAlchemy 方言是否已注册可用。

    官方方言包的可 import 模块名是 ``dmSQLAlchemy``（旧资料常写成
    ``sqlalchemy_dm``，那不是模块名，pip 上也没有这个发行包）。方言能否被
    ``dm+dmPython://`` 找到，最终取决于 SQLAlchemy 的 ``sqlalchemy.dialects``
    entry point 是否注册了 ``dm`` / ``dm.dmPython``，因此这里以 entry point
    为准，模块名仅作为兼容回退。
    """
    if _importable("dmSQLAlchemy") or _importable("sqlalchemy_dm"):
        return True
    try:
        names = {ep.name for ep in entry_points(group="sqlalchemy.dialects")}
    except TypeError:  # pragma: no cover - 老版本 importlib.metadata 无 group 参数
        names = {ep.name for ep in entry_points().get("sqlalchemy.dialects", [])}
    return bool(names & {"dm", "dm.dmPython"})


def driver_status(url: str | None = None) -> dict[str, Any]:
    """检查达梦驱动是否齐备：dmPython（DBAPI）+ 已注册的方言（dmSQLAlchemy）。

    只装 dmPython 不够：`dm+dmPython://` 需要方言包注册 entry point，
    否则 create_engine 直接抛 NoSuchModuleError。
    """
    target = resolve_url(url)
    try:
        backend = make_url(target).get_backend_name()
    except Exception:  # noqa: BLE001 连接串不合法时按未知后端处理
        backend = "unknown"
    requires_dm = backend.startswith("dm")
    dialect_ok = dm_dialect_registered()
    status: dict[str, Any] = {
        "url": mask_url(target),
        "backend": backend,
        "requires_dm_drivers": requires_dm,
        "dmPython": _importable("dmPython"),
        "dm_dialect": dialect_ok,
        "sqlalchemy_dm": dialect_ok,  # 兼容旧字段名（语义：方言是否可用）
    }
    status["ready"] = (not requires_dm) or (status["dmPython"] and dialect_ok)
    if status["ready"]:
        status["hint"] = None
    elif not dialect_ok:
        status["hint"] = (
            "缺少达梦 SQLAlchemy 方言：官方模块名为 dmSQLAlchemy（注册 entry point dm.dmPython），"
            "需从达梦安装介质 drivers/python/sqlalchemy 编译安装（见 docs/08）；"
            "sqlalchemy_dm 只是常见叫法、不是可 import 的模块名，pip 上装不到"
        )
    else:
        status["hint"] = "缺少 dmPython 驱动：需从达梦安装目录 drivers/python/dmPython 安装（见 docs/08）"
    return status


def create(url: str | None = None) -> Engine:
    """创建引擎（不建连接）。"""
    return create_engine(resolve_url(url), pool_pre_ping=True)


def _select_one(engine: Engine) -> str:
    """方言相关的最小连通性查询：达梦用 DUAL，其余直接 SELECT 1。"""
    return "SELECT 1 FROM DUAL" if engine.dialect.name == "dm" else "SELECT 1"


def _server_version(engine: Engine) -> str:
    """尽力取服务端版本；取不到就返回 unknown，不影响其他探测。"""
    candidates = ["SELECT BANNER FROM V$VERSION", "SELECT VERSION()", "SELECT @@VERSION"]
    if engine.dialect.name == "sqlite":
        candidates.insert(0, "SELECT sqlite_version()")
    for sql in candidates:
        try:
            with engine.connect() as conn:
                row = conn.execute(text(sql)).first()
            if row and row[0]:
                return str(row[0]).strip()[:120]
        except SQLAlchemyError:
            continue
    return "unknown"


def ping(url: str | None = None, timeout: float = DEFAULT_TCP_TIMEOUT) -> dict[str, Any]:
    """连接测试：TCP 可达性 + 数据库连接 + 服务端版本 + 延迟。"""
    target = resolve_url(url)
    host, port = endpoint_of(target)
    result: dict[str, Any] = {
        "url": mask_url(target),
        "backend": make_url(target).get_backend_name(),
        "host": host,
        "port": port,
        # 文件库（SQLite）没有主机端口，TCP 探测不适用。
        "tcp_reachable": tcp_probe(host, port, timeout) if host and port else None,
        "connected": False,
        "server_version": None,
        "latency_ms": None,
        "error": None,
    }
    result["drivers"] = driver_status(target)
    started = time.perf_counter()
    try:
        engine = create(target)
        with engine.connect() as conn:
            conn.execute(text(_select_one(engine)))
        result["connected"] = True
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        result["server_version"] = _server_version(engine)
        engine.dispose()
    except Exception as exc:  # noqa: BLE001 探测要把原因带回去，不抛给调用方
        result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return result


# --------------------------------------------------------------------------- #
# 表与结构
# --------------------------------------------------------------------------- #
def default_schema(engine: Engine, schema: str | None = None) -> str | None:
    """返回要用的 schema：显式优先；达梦取配置的 DM_SCHEMA；SQLite 无 schema。"""
    if schema:
        return schema
    return None if engine.dialect.name == "sqlite" else settings.dm_schema


def list_tables(engine: Engine, schema: str | None = None) -> list[str]:
    """列出库里的表名（按库内实际存储大小写返回）。

    优先用 SQLAlchemy inspector（由方言实现，达梦无需猜系统视图）；
    inspector 不可用时再退到下面几套系统视图 SQL。
    """
    dialect = engine.dialect.name
    owner = default_schema(engine, schema)
    try:
        return sorted(inspect(engine).get_table_names(schema=owner))
    except (SQLAlchemyError, NotImplementedError, AttributeError):
        # DM-1：方言未实现 get_table_names 时抛 NotImplementedError（非
        # SQLAlchemyError），原兜底永远不可达，反射失败直接 traceback。
        pass
    attempts: list[tuple[str, dict[str, Any]]] = []
    if dialect == "sqlite":
        attempts.append((
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name",
            {},
        ))
    elif dialect == "dm":
        if owner:
            attempts.append((
                "SELECT TABLE_NAME FROM ALL_TABLES WHERE OWNER = :owner ORDER BY TABLE_NAME",
                {"owner": owner.upper()},
            ))
        attempts.append(("SELECT TABLE_NAME FROM USER_TABLES ORDER BY TABLE_NAME", {}))
    attempts.append((
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = COALESCE(:owner, CURRENT_SCHEMA) ORDER BY table_name",
        {"owner": owner},
    ))

    last_error: Exception | None = None
    for sql, params in attempts:
        try:
            with engine.connect() as conn:
                rows = conn.execute(text(sql), params).scalars().all()
            return [str(row) for row in rows]
        except SQLAlchemyError as exc:
            last_error = exc
            continue
    raise RuntimeError(f"无法列出表：{last_error}")


def resolve_table(engine: Engine, table: str, schema: str | None = None) -> str:
    """把用户输入的表名解析成库内实际名称（大小写不敏感），不存在就报错。"""
    tables = list_tables(engine, schema)
    wanted = table.strip().lower()
    for name in tables:
        if name.lower() == wanted:
            return name
    raise ValueError(f"表不存在：{table}（可用 tables 子命令查看）")


def _qualified(engine: Engine, table: str, schema: str | None = None) -> str:
    """按方言引用规则拼出带 schema 的表名，防止标识符注入。"""
    preparer = engine.dialect.identifier_preparer
    owner = default_schema(engine, schema)
    quoted_table = preparer.quote(table)
    return f"{preparer.quote(owner)}.{quoted_table}" if owner else quoted_table


def describe_table(engine: Engine, table: str, schema: str | None = None) -> list[dict[str, Any]]:
    """返回列信息：名称、类型、长度、可空、默认值。"""
    name = resolve_table(engine, table, schema)
    dialect = engine.dialect.name
    owner = default_schema(engine, schema)

    try:
        inspector = inspect(engine)
        columns = inspector.get_columns(name, schema=owner)
        pk = set(inspector.get_pk_constraint(name, schema=owner).get("constrained_columns") or [])
        return [
            {
                "name": col["name"],
                "type": str(col["type"]),
                "length": getattr(col["type"], "length", None),
                "nullable": bool(col.get("nullable", True)),
                "default": col.get("default"),
                "primary_key": col["name"] in pk,
            }
            for col in columns
        ]
    except SQLAlchemyError:
        pass  # inspector 不支持时退到下面的方言 SQL

    if dialect == "sqlite":
        with engine.connect() as conn:
            rows = conn.execute(text(f"PRAGMA table_info({name})")).mappings().all()
        return [
            {
                "name": row["name"],
                "type": row["type"],
                "length": None,
                "nullable": not bool(row["notnull"]),
                "default": row["dflt_value"],
                "primary_key": bool(row["pk"]),
            }
            for row in rows
        ]

    if dialect == "dm":
        attempts = []
        if owner:
            attempts.append((
                "SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, NULLABLE, DATA_DEFAULT "
                "FROM ALL_TAB_COLUMNS WHERE OWNER = :owner AND TABLE_NAME = :table "
                "ORDER BY COLUMN_ID",
                {"owner": owner.upper(), "table": name.upper()},
            ))
        attempts.append((
            "SELECT COLUMN_NAME, DATA_TYPE, DATA_LENGTH, NULLABLE, DATA_DEFAULT "
            "FROM USER_TAB_COLUMNS WHERE TABLE_NAME = :table ORDER BY COLUMN_ID",
            {"table": name.upper()},
        ))
    else:
        attempts = [(
            "SELECT column_name, data_type, character_maximum_length, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name = :table ORDER BY ordinal_position",
            {"table": name},
        )]

    last_error: Exception | None = None
    for sql, params in attempts:
        try:
            with engine.connect() as conn:
                rows = conn.execute(text(sql), params).mappings().all()
            if not rows:
                continue
            return [
                {
                    "name": row.get("COLUMN_NAME") or row.get("column_name"),
                    "type": row.get("DATA_TYPE") or row.get("data_type"),
                    "length": row.get("DATA_LENGTH") or row.get("character_maximum_length"),
                    "nullable": str(row.get("NULLABLE") or row.get("is_nullable")).upper() in {"Y", "YES"},
                    "default": row.get("DATA_DEFAULT") or row.get("column_default"),
                    "primary_key": None,  # 主键约束需另查 ALL_CONSTRAINTS，此处不猜
                }
                for row in rows
            ]
        except SQLAlchemyError as exc:
            last_error = exc
            continue
    raise RuntimeError(f"无法读取表结构：{last_error}")


def count_rows(engine: Engine, table: str, schema: str | None = None) -> int:
    """统计表行数（先解析表名，再引用标识符）。"""
    name = resolve_table(engine, table, schema)
    with engine.connect() as conn:
        return int(conn.execute(text(f"SELECT COUNT(*) FROM {_qualified(engine, name, schema)}")).scalar_one())


# --------------------------------------------------------------------------- #
# 时间语义
# --------------------------------------------------------------------------- #
def _as_datetime(value: Any) -> datetime | None:
    """把库返回的时间值规整成 naive datetime；解析不了返回 None。

    SQLite 的 `CURRENT_TIMESTAMP` 会返回字符串，达梦返回 datetime，两边都要能判。
    """
    if isinstance(value, datetime):
        # DM-2：aware datetime 必须先换算成 UTC 再去时区，否则 +08:00 的
        # 08:00 会被当成 UTC 08:00，与 now(UTC) 比得 +8h，D7 误报本地时间。
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value.replace(tzinfo=None)
    if isinstance(value, str):
        text_value = value.strip().replace("T", " ")
        try:
            return datetime.fromisoformat(text_value)
        except ValueError:
            return None
    return None



def probe_now(engine: Engine) -> dict[str, Any]:
    """探测库内 `CURRENT_TIMESTAMP` 是否为 UTC（P3 统计边界依赖此语义）。

    判据与 `verify_dm_dialect.py` 的 D7 一致：与 `datetime.now(UTC)` 差值在
    -5s ~ +(耗时+5s) 内视为 UTC；偏差接近整小时则疑似数据库本地时间。
    """
    sql = (
        "SELECT CURRENT_TIMESTAMP FROM DUAL"
        if engine.dialect.name == "dm"
        else "SELECT CURRENT_TIMESTAMP"
    )
    before = datetime.now(UTC).replace(tzinfo=None)
    with engine.connect() as conn:
        value = conn.execute(text(sql)).scalar_one()
    after = datetime.now(UTC).replace(tzinfo=None)
    value = _as_datetime(value)
    if value is None:
        return {"db_now": str(value), "python_utc": before.isoformat(sep=" "), "is_utc": None,
                "delta_seconds": None, "note": "返回值无法解析为时间，无法判定"}
    delta = (value - before).total_seconds()
    window = (after - before).total_seconds() + 5
    return {
        "db_now": value.isoformat(sep=" "),
        "python_utc": before.isoformat(sep=" "),
        "delta_seconds": round(delta, 2),
        "is_utc": -5 <= delta <= window,
        "note": None if -5 <= delta <= window else "疑似数据库本地时间，统计边界需改用显式 UTC 写入",
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return
    if isinstance(payload, dict):
        for key, value in payload.items():
            print(f"{key}: {value}")
    elif isinstance(payload, list):
        for item in payload:
            print(item)
    else:
        print(payload)


def main(argv: list[str] | None = None) -> int:
    """命令行入口；退出码 0=成功，1=执行失败，2=参数问题。"""
    parser = argparse.ArgumentParser(description="数据库只读运维工具（达梦 / SQLite）")
    parser.add_argument("--url", default=None, help="连接串；省略则取 DATABASE_URL")
    parser.add_argument("--schema", default=None, help="schema；省略则达梦取 DM_SCHEMA")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ping", help="连接测试（TCP + 数据库 + 版本 + 延迟）")
    sub.add_parser("doctor", help="只检查驱动是否齐备（不连库）")
    sub.add_parser("tables", help="列出所有表")
    desc = sub.add_parser("describe", help="查看表结构")
    desc.add_argument("table")
    cnt = sub.add_parser("count", help="统计表行数")
    cnt.add_argument("table")
    sub.add_parser("now", help="探测库内 CURRENT_TIMESTAMP 是否为 UTC")

    args = parser.parse_args(argv)
    target = resolve_url(args.url)

    if args.command == "doctor":
        status = driver_status(target)
        _emit(status, args.json)
        return 0 if status["ready"] else 1

    if args.command == "ping":
        result = ping(target)
        _emit(result, args.json)
        return 0 if result["connected"] else 1

    # 其余子命令要先确认驱动齐备，否则报错信息难懂（NoSuchModuleError）。
    status = driver_status(target)
    if not status["ready"]:
        print(f"驱动未就绪：{status['hint']}", file=sys.stderr)
        return 1

    try:
        engine = create(target)
        try:
            if args.command == "tables":
                _emit(list_tables(engine, args.schema), args.json)
            elif args.command == "describe":
                _emit(describe_table(engine, args.table, args.schema), args.json)
            elif args.command == "count":
                _emit({args.table: count_rows(engine, args.table, args.schema)}, args.json)
            else:
                _emit(probe_now(engine), args.json)
        finally:
            engine.dispose()
    except (SQLAlchemyError, RuntimeError, ValueError) as exc:
        print(f"执行失败：{type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
