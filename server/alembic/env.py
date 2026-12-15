from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, event, pool

from app.core.config import settings
from app.core.database import Base
from app import models  # noqa: F401


config = context.config
# 允许测试/运维显式传入 sqlalchemy.url（例如 PG 集成测试）；
# 配置文件为空时仍回退到应用 .env 中的 DATABASE_URL。
if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", settings.database_url)
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(url=config.get_main_option("sqlalchemy.url"), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}), prefix="sqlalchemy.", poolclass=pool.NullPool
    )
    # P2-1：迁移连接也要固定 PG 时区，否则 0010 的 CURRENT_TIMESTAMP
    # 会按 PG 服务器默认时区落库，与应用写入的 UTC-naive 差几小时。
    if settings.is_postgres and settings.pg_timezone:
        timezone = settings.pg_timezone

        @event.listens_for(connectable, "connect")
        def _pg_timezone(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute(f"SET TIME ZONE '{timezone}'")
            cursor.close()

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
