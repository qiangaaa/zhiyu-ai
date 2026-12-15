"""Run real Alembic migrations on a temp DB and assert they match the models.

conftest uses Base.metadata.create_all for speed, which never executes the
migration scripts. This test closes that gap: if a model changes without a
matching migration (or vice versa), the table/column sets diverge and it fails.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

SERVER_ROOT = Path(__file__).resolve().parents[1]


def _upgrade(url: str, revision: str) -> None:
    cfg = Config(str(SERVER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, revision)


def test_migrations_match_models(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.core.database import Base

    db_path = tmp_path / "mig.db"
    url = f"sqlite:///{db_path}"
    monkeypatch.setattr(settings, "database_url", url)

    _upgrade(url, "head")

    engine = create_engine(url)
    insp = inspect(engine)
    migrated_tables = set(insp.get_table_names()) - {"alembic_version"}
    expected_tables = set(Base.metadata.tables)
    assert migrated_tables == expected_tables, (
        f"迁移与模型表不一致：仅迁移有 {migrated_tables - expected_tables}，"
        f"仅模型有 {expected_tables - migrated_tables}"
    )

    # 抽查 0002/0004 新增的列，防止漏掉迁移。
    users_cols = {c["name"] for c in insp.get_columns("users")}
    assert {"department", "employee_no", "phone_ext", "token_version"} <= users_cols
    assert "email" not in users_cols
    docs_cols = {c["name"] for c in insp.get_columns("documents")}
    assert "text_page_count" in docs_cols
    # W1：迁移必须幂等插入不可登录的系统账号，供内部知识库归属。
    with engine.connect() as conn:
        row = conn.execute(text(
            "SELECT role, status FROM users WHERE username = '__system_general_kb__'"
        )).fetchone()
    assert row is not None and row[0] == "system" and row[1] == "disabled"
    engine.dispose()
