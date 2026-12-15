"""达梦实机方言验证（D1–D7 + 时间精度）。

在已装 dmPython 且数据库可达的离线机上运行：

    set DATABASE_URL=dm+dmPython://AIASSISTANT:<密码>@<主机>:5236
    python scripts/verify_dm_dialect.py

**不触碰任何业务表**：只建/删 `zhiyu_dm_probe_*` 探测表；启动时先清掉历史残留，
结束时（含中途异常）统一 DROP，退出后库内应零残留。
退出码：0=全过，1=有失败项，2=未配置或连不上（**不是**「全过」）。

2026-12-09 按第三轮审查返工：
- V1 所有探测表注册到同一个 MetaData，`drop_all` 放进 `finally`（原来只删最后一张）；
- V2 时间精度改为测「Python datetime → 列 → 读回」，不再测 `func.now()` 的微秒；
- V3 D6 加上真实外键，并断言「先删父报错、先删子后删父成功」；
- V4 D1 改用 ORM `.limit()/.offset()` 并打印实际 SQL；补 `key` 关键字列探测；
- V5 CLOB 改用中文长文本；docstring 措辞与实现对齐。
"""
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

# 允许从 server/ 目录直接运行脚本时导入 app 包。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import (  # noqa: E402
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError, SQLAlchemyError  # noqa: E402

CHECKS: list[tuple[str, str, bool]] = []

# 所有探测表共用一个 MetaData，清理时才能一次删干净。
PROBE_META = MetaData()
PROBE_PREFIX = "zhiyu_dm_probe_"
# 启动时按名兜底清理的历史残留表（上一版脚本只删最后一张，会留下这些）。
KNOWN_PROBE_TABLES = (
    "bool", "read", "key", "clob", "parent", "child", "cascade_parent",
    "cascade_child", "limit", "time", "now", "now_tz",
)


def record(name: str, detail: str, ok: bool) -> None:
    """记录一项验证结果并立即打印。"""
    CHECKS.append((name, detail, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def _is_fk_violation(exc: Exception) -> bool:
    """达梦可能把 FK 违例包成原始 DBAPIError，按错误文本识别。

    N3：不能用宽泛的 "constraint"（NOT NULL/CHECK/唯一约束都会报），
    否则「外键未生效」会被误判成 PASS。
    """
    hint = str(exc).lower()
    return any(k in hint for k in ("foreign key", "fk ", "引用", "外键"))


def probe_table(name: str, *columns) -> Table:
    """在共享 MetaData 上注册一张探测表。"""
    return Table(f"{PROBE_PREFIX}{name}", PROBE_META, *columns)


def drop_leftovers(engine) -> None:
    """按名删除可能残留的探测表，忽略「表不存在」错误。"""
    for suffix in KNOWN_PROBE_TABLES:
        try:
            with engine.begin() as conn:
                conn.execute(text(f"DROP TABLE IF EXISTS {PROBE_PREFIX}{suffix}"))
        except SQLAlchemyError:
            # 个别方言不支持 IF EXISTS；表不存在时直接失败也无妨。
            pass


def main(url: str | None = None, *, require_dm: bool = True) -> int:
    """跑完方言验证与时间精度探测；返回退出码。"""
    # 同一进程重复调用时清空上一次的探测表定义与结果，避免重复定义报错。
    PROBE_META.clear()
    CHECKS.clear()
    url = url or os.environ.get("DATABASE_URL", "")
    if not url or (require_dm and not url.startswith("dm+")):
        print("请先设置 DATABASE_URL=dm+dmPython://...@host:5236")
        return 2
    print(f"目标: {url.split('@')[-1]}（账号信息已省略）\n")

    try:
        engine = create_engine(url)
        if engine.dialect.name == "sqlite":
            # 仅用于 SQLite 自检：外键约束默认关闭，不开的话 D6 的"先删父应报错"测不出来。
            # 必须赶在第一次建连接之前注册，否则池里已有连接不会生效。
            @event.listens_for(engine, "connect")
            def _enable_sqlite_fk(dbapi_connection, _record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        with engine.connect() as conn:
            # 达梦按惯例要求 FROM DUAL；其余方言直接 SELECT 1。
            probe_sql = "SELECT 1 FROM DUAL" if engine.dialect.name == "dm" else "SELECT 1"
            conn.execute(text(probe_sql))
    except SQLAlchemyError as exc:
        print(f"连接失败: {type(exc).__name__}: {exc}")
        return 2
    print("连接成功\n")

    try:
        drop_leftovers(engine)
        _run_checks(engine)
    finally:
        # V1：无论中途异常与否都清理，且清理的是共享 MetaData 里的全部探测表。
        # DM-4：drop_all 与兜底清理分开 try——原来共用一个 try，前者抛异常
        # 会导致后者不执行，"零残留"从未被真正断言。
        for label, cleanup in (
            ("drop_all", lambda: PROBE_META.drop_all(engine)),
            ("兜底清理", lambda: drop_leftovers(engine)),
        ):
            try:
                cleanup()
            except SQLAlchemyError as exc:
                print(f"清理探测表失败（{label}，需手工 DROP {PROBE_PREFIX}*）: {exc}")
        # 清理后重新列一次表并断言零残留，让清理结果可观测、可失败。
        try:
            leftovers = [
                t for t in inspect(engine).get_table_names()
                if t.lower().startswith(PROBE_PREFIX.lower())
            ]
            if leftovers:
                print(f"清理失败：仍有探测表残留 {leftovers}")
                CHECKS.append(("清理零残留", ", ".join(leftovers), False))
            else:
                CHECKS.append(("清理零残留", "零残留", True))
        except SQLAlchemyError as exc:
            CHECKS.append(("清理零残留", f"{type(exc).__name__}: {exc}", False))

    passed = sum(ok for _, _, ok in CHECKS)
    print(f"\n总计: {passed}/{len(CHECKS)} 通过")
    return 0 if all(ok for _, _, ok in CHECKS) else 1


def _run_checks(engine) -> None:  # noqa: C901 各项独立探测，拆开反而更难读
    """逐项执行方言验证；每项自己捕获异常记为 FAIL。"""
    # D1 LIMIT/OFFSET：必须走 ORM，方言可能生成 FETCH FIRST / ROWNUM 而非 LIMIT。
    try:
        tmp = probe_table("limit", Column("id", Integer, primary_key=True))
        PROBE_META.create_all(engine, tables=[tmp])
        with engine.begin() as conn:
            conn.execute(tmp.insert(), [{"id": i} for i in range(1, 4)])
            stmt = select(tmp.c.id).order_by(tmp.c.id).limit(1).offset(1)
            compiled = str(stmt.compile(dialect=engine.dialect))
            rows = conn.execute(stmt).scalars().all()
        record("D1 LIMIT/OFFSET", f"实际 SQL: {compiled}；返回 {rows}", rows == [2])
    except SQLAlchemyError as exc:
        record("D1 LIMIT/OFFSET", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D2 Boolean 映射（验证 bool 写入读回）
    try:
        tmp = probe_table(
            "bool",
            Column("id", Integer, primary_key=True),
            Column("flag", Boolean, nullable=False),
        )
        PROBE_META.create_all(engine, tables=[tmp])
        with engine.begin() as conn:
            conn.execute(tmp.insert().values(id=1, flag=True))
            row = conn.execute(select(tmp.c.flag).where(tmp.c.id == 1)).scalar_one()
        record("D2 Boolean 映射", f"写入 True 读回 {row!r}", row is True)
    except SQLAlchemyError as exc:
        record("D2 Boolean 映射", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D3 func.now() server_default 可用
    try:
        tmp = probe_table(
            "now",
            Column("id", Integer, primary_key=True),
            Column("ts", DateTime, server_default=func.now()),
        )
        PROBE_META.create_all(engine, tables=[tmp])
        with engine.begin() as conn:
            conn.execute(tmp.insert().values(id=1))
            value = conn.execute(select(tmp.c.ts).where(tmp.c.id == 1)).scalar_one()
        record("D3 func.now()", f"server_default 返回 {value!r}", value is not None)
    except SQLAlchemyError as exc:
        record("D3 func.now()", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D4 保留字列：read（P2 notifications）与 key（P0.5 app_settings）
    for suffix, column_name in (("read", "read"), ("key", "key")):
        try:
            tmp = probe_table(
                suffix,
                Column("id", Integer, primary_key=True),
                Column(column_name, Text),
            )
            PROBE_META.create_all(engine, tables=[tmp])
            with engine.begin() as conn:
                conn.execute(tmp.insert().values(id=1, **{column_name: "probe"}))
                value = conn.execute(
                    select(tmp.c[column_name]).where(tmp.c.id == 1)
                ).scalar_one()
            record(f"D4 保留字 {column_name}", f"读写正常，值={value!r}", value == "probe")
        except SQLAlchemyError as exc:
            record(f"D4 保留字 {column_name}", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D5 Text/CLOB：中文长文本，覆盖 GBK/编码问题
    try:
        payload = "知语" * 3000
        tmp = probe_table("clob", Column("id", Integer, primary_key=True), Column("body", Text))
        PROBE_META.create_all(engine, tables=[tmp])
        with engine.begin() as conn:
            conn.execute(tmp.insert().values(id=1, body=payload))
            value = conn.execute(select(tmp.c.body).where(tmp.c.id == 1)).scalar_one()
        record(
            "D5 Text/CLOB",
            f"中文 {len(payload)} 字符读写一致: {len(value) if value else 0}",
            value == payload,
        )
    except SQLAlchemyError as exc:
        record("D5 Text/CLOB", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D6 事务与外键：必须有真实 FK，否则这条 PASS 什么也证明不了。
    try:
        parent = probe_table("parent", Column("id", Integer, primary_key=True))
        child = probe_table(
            "child",
            Column("id", Integer, primary_key=True),
            Column("parent_id", Integer, ForeignKey(f"{PROBE_PREFIX}parent.id")),
        )
        PROBE_META.create_all(engine, tables=[parent, child])
        blocked = False
        with engine.begin() as conn:
            conn.execute(parent.insert().values(id=1))
            conn.execute(child.insert().values(id=1, parent_id=1))
        try:
            with engine.begin() as conn:
                conn.execute(parent.delete().where(parent.c.id == 1))
        except IntegrityError:
            blocked = True
        except SQLAlchemyError as exc:
            # DM-3：达梦可能把 FK 违例包成原始 DBAPIError 而非 IntegrityError，
            # 不能因此把「外键其实生效」误报成 FAIL。
            if _is_fk_violation(exc):
                blocked = True
            else:
                raise
        with engine.begin() as conn:
            conn.execute(child.delete().where(child.c.parent_id == 1))
            conn.execute(parent.delete().where(parent.c.id == 1))
        record(
            "D6 事务与 FK",
            f"先删父{'被外键拦截' if blocked else '未被拦截（外键未生效）'}；先删子再删父成功",
            blocked,
        )
    except SQLAlchemyError as exc:
        record("D6 事务与 FK", f"{type(exc).__name__}: {str(exc)[:160]}", False)

    # D6b ON DELETE CASCADE 对照：仅记录观测结果，业务层本来就显式删关联记录。
    try:
        cparent = probe_table("cascade_parent", Column("id", Integer, primary_key=True))
        cchild = probe_table(
            "cascade_child",
            Column("id", Integer, primary_key=True),
            Column(
                "parent_id",
                Integer,
                ForeignKey(f"{PROBE_PREFIX}cascade_parent.id", ondelete="CASCADE"),
            ),
        )
        PROBE_META.create_all(engine, tables=[cparent, cchild])
        with engine.begin() as conn:
            conn.execute(cparent.insert().values(id=1))
            conn.execute(cchild.insert().values(id=1, parent_id=1))
            conn.execute(cparent.delete().where(cparent.c.id == 1))
            left = conn.execute(select(cchild.c.id)).scalars().all()
        record("D6b ON DELETE CASCADE", f"删父后子表剩余 {left}（观测项，不影响退出码）", True)
    except SQLAlchemyError as exc:
        record("D6b ON DELETE CASCADE", f"观测失败: {type(exc).__name__}: {str(exc)[:160]}", True)

    # D8 String(n) 字节长度语义：DM 默认按字节计长（LENGTH_IN_CHAR=0），
    # String(80) 显示名写 40 个汉字（120 字节）会超长失败——上线首日最易爆的点。
    try:
        tmp = probe_table(
            "str_len",
            Column("id", Integer, primary_key=True),
            Column("short_name", String(80)),
            Column("description", String(500)),
        )
        PROBE_META.create_all(engine, tables=[tmp], checkfirst=True)
        name_value = "员" * 40      # 40 汉字 = 120 字节 > 80
        desc_value = "说" * 200     # 200 汉字 = 600 字节 > 500
        with engine.begin() as conn:
            conn.execute(tmp.insert().values(id=1, short_name=name_value, description=desc_value))
            got = conn.execute(
                select(tmp.c.short_name, tmp.c.description).where(tmp.c.id == 1)
            ).one()
        byte_semantics = got.short_name == name_value and got.description == desc_value
        # 输出 LENGTH_IN_CHAR 供运维判断；DM 无此参数时该查询会失败，忽略即可。
        length_in_char = "unknown"
        if engine.dialect.name == "dm":
            try:
                with engine.connect() as conn:
                    row = conn.execute(text("SELECT PARSE_VALUE FROM V$DM_INI WHERE PARA_NAME = 'LENGTH_IN_CHAR'")).first()
                    if row:
                        length_in_char = str(row[0])
            except SQLAlchemyError:
                pass
        record(
            "D8 String(n) 汉字长度",
            f"40/200 汉字写入 {'按字符计长（安全）' if byte_semantics else '被截断或失败（按字节计长）'}"
            f"；LENGTH_IN_CHAR={length_in_char}",
            byte_semantics,
        )
    except SQLAlchemyError as exc:
        record("D8 String(n) 汉字长度", f"探测失败: {type(exc).__name__}: {str(exc)[:160]}", False)

    # D7 server_default 时区语义（P3 统计按 UTC-naive 比较）
    try:
        tmp = probe_table(
            "now_tz",
            Column("id", Integer, primary_key=True),
            Column("created_at", DateTime, server_default=func.now()),
        )
        PROBE_META.create_all(engine, tables=[tmp], checkfirst=True)
        before = datetime.now(UTC).replace(tzinfo=None)
        with engine.begin() as conn:
            conn.execute(tmp.insert().values(id=2))  # 故意不传 created_at
            value = conn.execute(select(tmp.c.created_at).where(tmp.c.id == 2)).scalar_one()
        after = datetime.now(UTC).replace(tzinfo=None)
        delta = (value - before).total_seconds()
        window = (after - before).total_seconds() + 5
        is_utc = -5 <= delta <= window
        record(
            "D7 server_default 时区",
            f"读回 {value!r}，与 UTC 差 {delta:.1f}s（窗口 -5~+{window:.1f}s）"
            + ("" if is_utc else "；疑似数据库本地时间，需把这几列改为 Python 显式 datetime.now(UTC)"),
            is_utc,
        )
    except (SQLAlchemyError, AttributeError, TypeError) as exc:
        record("D7 server_default 时区", f"探测失败: {type(exc).__name__}: {str(exc)[:160]}", False)

    # 时间精度：测「Python datetime → 列 → 读回」，这才是消息排序是否需要 seq 的依据。
    try:
        tmp = probe_table(
            "time",
            Column("id", Integer, primary_key=True),
            Column("created_at", DateTime),
        )
        PROBE_META.create_all(engine, tables=[tmp])
        t0 = datetime(2026, 1, 1, 0, 0, 0, 123456)
        t1 = datetime(2026, 1, 1, 0, 0, 0, 124456)  # 仅差 1ms
        with engine.begin() as conn:
            conn.execute(tmp.insert(), [{"id": 1, "created_at": t0}, {"id": 2, "created_at": t1}])
            rows = conn.execute(select(tmp.c.created_at).order_by(tmp.c.created_at)).scalars().all()
        has_micro = (
            len(rows) == 2
            and rows[0].microsecond == 123456
            and rows[1].microsecond == 124456
            and rows[0] != rows[1]
        )
        record(
            "时间精度",
            f"写入 123456/124456 微秒，读回 {rows}；"
            + ("列保留微秒，消息排序无需 messages.seq" if has_micro else "列截断微秒，需加 messages.seq 迁移"),
            has_micro,
        )
    except (SQLAlchemyError, AttributeError, TypeError) as exc:
        record("时间精度", f"探测失败: {type(exc).__name__}: {str(exc)[:160]}", False)


if __name__ == "__main__":
    raise SystemExit(main())
