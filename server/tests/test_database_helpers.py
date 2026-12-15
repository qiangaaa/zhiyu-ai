"""app/core/database.py 通用访问助手的自检用例（临时 SQLite，不碰应用库）。

覆盖：建表、列表、连接/事务、查询助手、ORM 会话与写操作提交。
达梦方言差异由 SQLAlchemy 处理，这里验证的是与方言无关的控制流。
"""
import pytest
from sqlalchemy import create_engine, text

from app.core import database
from app.models import User  # noqa: F401 触发 ORM 元数据注册


@pytest.fixture
def engine(tmp_path):
    """临时 SQLite 引擎；测试里所有助手都显式传 bind，避免动应用库。"""
    eng = create_engine(f"sqlite:///{(tmp_path / 'helpers.db').as_posix()}")
    yield eng
    eng.dispose()


def test_create_all_creates_every_orm_table(engine):
    database.create_all(bind=engine)
    names = database.table_names(engine)
    assert set(names) == set(database.Base.metadata.tables)
    assert "users" in names and "messages" in names
    # 幂等：重复建表不报错。
    database.create_all(bind=engine)
    assert database.table_names(engine) == names


def test_create_all_can_limit_tables(engine):
    users = database.Base.metadata.tables["users"]
    database.create_all(tables=[users], bind=engine)
    assert database.table_names(engine) == ["users"]


def test_fetch_helpers(engine):
    database.create_all(bind=engine)
    assert database.fetch_all("SELECT 1 AS n", bind=engine) == [{"n": 1}]
    assert database.fetch_one("SELECT 1 AS n", bind=engine) == {"n": 1}
    assert database.scalar("SELECT 1", bind=engine) == 1
    assert database.fetch_one("SELECT 1 AS n WHERE 1 = 0", bind=engine) is None
    # 命名参数正常绑定，不做字符串拼接。
    assert database.scalar("SELECT :v", {"v": 42}, bind=engine) == 42


def test_execute_commits_and_returns_rowcount(engine):
    database.create_all(bind=engine)
    affected = database.execute(
        "INSERT INTO users (id, username, display_name, password_hash, role, status, "
        "security_question, security_answer_hash, token_version) "
        "VALUES (:id, :u, :d, :p, 'member', 'active', 'q', 'a', 0)",
        {"id": "u1", "u": "tester", "d": "测试", "p": "hash"},
        bind=engine,
    )
    assert affected == 1
    # execute 已提交，另开连接也能读到。
    assert database.scalar("SELECT COUNT(*) FROM users", bind=engine) == 1
    assert database.fetch_one("SELECT username FROM users", bind=engine) == {"username": "tester"}

    assert database.execute("UPDATE users SET display_name = :d", {"d": "改名"}, bind=engine) == 1
    assert database.scalar("SELECT display_name FROM users", bind=engine) == "改名"
    assert database.execute("DELETE FROM users", bind=engine) == 1
    assert database.scalar("SELECT COUNT(*) FROM users", bind=engine) == 0


def test_connection_context_closes(engine):
    database.create_all(bind=engine)
    with database.connection(engine) as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
    # 退出后连接已关闭，再执行会报错。
    with pytest.raises(Exception):  # noqa: B017 具体异常类型随驱动而定
        conn.execute(text("SELECT 1"))


def test_transaction_commits_on_success(engine):
    database.create_all(bind=engine)
    with database.transaction(engine) as conn:
        conn.execute(text("INSERT INTO app_settings (key, value) VALUES ('k', 'v')"))
    assert database.scalar("SELECT COUNT(*) FROM app_settings", bind=engine) == 1


def test_transaction_rolls_back_on_error(engine):
    database.create_all(bind=engine)
    with pytest.raises(RuntimeError):
        with database.transaction(engine) as conn:
            conn.execute(text("INSERT INTO app_settings (key, value) VALUES ('k', 'v')"))
            raise RuntimeError("模拟中途失败")
    assert database.scalar("SELECT COUNT(*) FROM app_settings", bind=engine) == 0


def test_session_uses_given_bind(engine):
    database.create_all(bind=engine)
    db = database.session(engine)
    try:
        assert db.query(User).count() == 0
        db.add(User(
            username="orm", display_name="ORM", password_hash="h",
            security_question="q", security_answer_hash="a",
        ))
        db.commit()
        assert db.query(User).count() == 1
    finally:
        db.close()
    assert database.scalar("SELECT COUNT(*) FROM users", bind=engine) == 1


def test_helpers_default_to_app_engine_without_touching_it():
    """不传 bind 时用应用引擎；这里只验证默认解析，不执行任何写操作。"""
    assert database._bind(None) is database.get_engine()
    assert database._bind("sentinel") == "sentinel"  # type: ignore[arg-type]
