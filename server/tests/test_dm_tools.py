"""数据库只读运维工具（scripts/dm_tools.py）的自检用例。

用临时 SQLite 覆盖：连接、列表、结构、计数、时间语义、驱动自检与错误分支。
达梦方言分支（ALL_TABLES / DUAL 等）无法在本机验证，等实机接通后补。
"""
import pytest
from sqlalchemy import create_engine, text

from scripts import dm_tools

DM_URL = "dm+dmPython://AIASSISTANT:secret@192.168.1.111:5236"


@pytest.fixture
def engine(tmp_path):
    """建一个含两张表的临时 SQLite。"""
    url = f"sqlite:///{(tmp_path / 'tools.db').as_posix()}"
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, name VARCHAR(80) NOT NULL)"))
        conn.execute(text("CREATE TABLE messages (id VARCHAR(36) PRIMARY KEY, body TEXT)"))
        conn.execute(text("INSERT INTO users (id, name) VALUES ('u1', '张三')"))
        conn.execute(text("INSERT INTO users (id, name) VALUES ('u2', '李四')"))
        conn.execute(text("INSERT INTO messages (id, body) VALUES ('m1', '你好')"))
    yield eng
    eng.dispose()


def test_list_tables(engine):
    assert dm_tools.list_tables(engine) == ["messages", "users"]


def test_describe_table(engine):
    columns = dm_tools.describe_table(engine, "users")
    by_name = {c["name"]: c for c in columns}
    assert set(by_name) == {"id", "name"}
    assert by_name["id"]["primary_key"] is True
    assert by_name["name"]["nullable"] is False
    assert by_name["name"]["type"].upper().startswith("VARCHAR")


def test_count_rows(engine):
    assert dm_tools.count_rows(engine, "users") == 2
    assert dm_tools.count_rows(engine, "messages") == 1


def test_resolve_table_is_case_insensitive(engine):
    assert dm_tools.resolve_table(engine, "USERS") == "users"
    with pytest.raises(ValueError, match="表不存在"):
        dm_tools.resolve_table(engine, "no_such_table")
    # 表名先解析再引用，注入片段不会被当成 SQL 执行。
    with pytest.raises(ValueError):
        dm_tools.count_rows(engine, "users; DROP TABLE users")


def test_probe_now_reports_utc(engine):
    result = dm_tools.probe_now(engine)
    assert result["is_utc"] is True
    assert result["note"] is None
    assert result["delta_seconds"] is not None


def test_ping_on_sqlite_file(tmp_path):
    url = f"sqlite:///{(tmp_path / 'ping.db').as_posix()}"
    result = dm_tools.ping(url)
    assert result["connected"] is True
    assert result["backend"] == "sqlite"
    # 文件库没有主机端口，TCP 探测不适用。
    assert result["tcp_reachable"] is None
    assert result["error"] is None


def test_tcp_probe_closed_port():
    assert dm_tools.tcp_probe("127.0.0.1", 1, timeout=0.2) is False
    assert dm_tools.tcp_probe(None, None) is False


def test_mask_url_hides_password():
    masked = dm_tools.mask_url(DM_URL)
    assert "secret" not in masked
    assert "***" in masked
    assert "192.168.1.111" in masked


def test_driver_status_for_sqlite_is_ready(engine):
    status = dm_tools.driver_status("sqlite:///x.db")
    assert status["requires_dm_drivers"] is False
    assert status["ready"] is True
    assert status["hint"] is None


class _FakeEP:
    def __init__(self, name):
        self.name = name


def test_dm_dialect_registered_by_module_name(monkeypatch):
    """官方模块名 dmSQLAlchemy 与旧称 sqlalchemy_dm 都应被识别。"""
    monkeypatch.setattr(dm_tools, "entry_points", lambda **_: [])
    monkeypatch.setattr(dm_tools, "_importable", lambda m: m == "dmSQLAlchemy")
    assert dm_tools.dm_dialect_registered() is True
    monkeypatch.setattr(dm_tools, "_importable", lambda m: m == "sqlalchemy_dm")
    assert dm_tools.dm_dialect_registered() is True
    monkeypatch.setattr(dm_tools, "_importable", lambda _m: False)
    assert dm_tools.dm_dialect_registered() is False


def test_dm_dialect_registered_by_entry_point(monkeypatch):
    """模块名不在时，entry point 里的 dm.dmPython 也算已注册。"""
    monkeypatch.setattr(dm_tools, "_importable", lambda _m: False)
    monkeypatch.setattr(
        dm_tools,
        "entry_points",
        lambda **_: [_FakeEP("sqlite"), _FakeEP("dm.dmPython")],
    )
    assert dm_tools.dm_dialect_registered() is True


def test_driver_status_for_dm_requires_both_drivers(monkeypatch):
    # 只有 dmPython，方言没注册 → 未就绪，提示装方言。
    monkeypatch.setattr(dm_tools, "_importable", lambda module: module == "dmPython")
    monkeypatch.setattr(dm_tools, "dm_dialect_registered", lambda: False)
    status = dm_tools.driver_status(DM_URL)
    assert status["requires_dm_drivers"] is True
    assert status["ready"] is False
    assert "dmSQLAlchemy" in status["hint"]

    # 方言已注册、缺 dmPython → 未就绪，提示装 dmPython。
    monkeypatch.setattr(dm_tools, "_importable", lambda _module: False)
    monkeypatch.setattr(dm_tools, "dm_dialect_registered", lambda: True)
    status = dm_tools.driver_status(DM_URL)
    assert status["ready"] is False
    assert "dmPython" in status["hint"]

    # 两者齐备 → 就绪。
    monkeypatch.setattr(dm_tools, "_importable", lambda _module: True)
    status = dm_tools.driver_status(DM_URL)
    assert status["ready"] is True
    assert status["dm_dialect"] is True
    assert status["sqlalchemy_dm"] is True  # 旧字段名兼容


def test_cli_tables_and_count(engine, capsys):
    url = str(engine.url)
    assert dm_tools.main(["--url", url, "tables"]) == 0
    assert "users" in capsys.readouterr().out

    assert dm_tools.main(["--url", url, "--json", "count", "users"]) == 0
    assert '"users": 2' in capsys.readouterr().out

    # 表不存在返回 1，且不抛异常。
    assert dm_tools.main(["--url", url, "describe", "nope"]) == 1


def test_cli_doctor_reports_missing_driver(monkeypatch, capsys):
    monkeypatch.setattr(dm_tools, "_importable", lambda module: module == "dmPython")
    monkeypatch.setattr(dm_tools, "dm_dialect_registered", lambda: False)
    assert dm_tools.main(["--url", DM_URL, "doctor"]) == 1
    assert "dmSQLAlchemy" in capsys.readouterr().out


def test_fk_violation_detection_is_not_too_broad():
    """N3：D6 的 FK 识别不能把普通 constraint 报错也算成外键生效。"""
    from scripts import verify_dm_dialect

    assert verify_dm_dialect._is_fk_violation(Exception("ORA-02291: foreign key constraint violated"))
    assert verify_dm_dialect._is_fk_violation(Exception("违反外键引用约束"))
    # NOT NULL / CHECK / UNIQUE 的 constraint 报错不应算 FK。
    assert not verify_dm_dialect._is_fk_violation(Exception("NOT NULL constraint violated"))
    assert not verify_dm_dialect._is_fk_violation(Exception("CHECK constraint failed"))
    assert not verify_dm_dialect._is_fk_violation(Exception("unique constraint violated"))


