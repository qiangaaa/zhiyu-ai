"""通用对话会话工作区：会话置顶、分组与默认落地页调整。

Revision ID: 0014_general_session_workspace
Revises: 0013_collab_user_blocks
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0014_general_session_workspace"
down_revision = "0013_collab_user_blocks"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
USERS = f"{SCHEMA}.users" if SCHEMA else "users"
USER_SETTINGS = f"{SCHEMA}.user_settings" if SCHEMA else "user_settings"
GROUP_FK_NAME = "fk_conversations_group_id"


def upgrade() -> None:
    """升级：新建分组表、会话加置顶/分组列，并把存量 portal 偏好迁为 chat。"""
    op.create_table(
        "conversation_groups",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], [f"{USERS}.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "name", name="uq_conversation_groups_user_name"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_conversation_groups_user_id", "conversation_groups", ["user_id"], schema=SCHEMA
    )

    # SQLite 不支持 ALTER 加外键，用 batch 重建表；PG/达梦直接加列并建约束。
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("conversations", schema=SCHEMA) as batch:
            batch.add_column(sa.Column("pinned_at", sa.DateTime(), nullable=True))
            batch.add_column(sa.Column("group_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                GROUP_FK_NAME,
                "conversation_groups",
                ["group_id"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        op.add_column(
            "conversations", sa.Column("pinned_at", sa.DateTime(), nullable=True), schema=SCHEMA
        )
        op.add_column(
            "conversations", sa.Column("group_id", sa.String(36), nullable=True), schema=SCHEMA
        )
        op.create_foreign_key(
            GROUP_FK_NAME,
            "conversations",
            "conversation_groups",
            ["group_id"],
            ["id"],
            ondelete="SET NULL",
            source_schema=SCHEMA,
            referent_schema=SCHEMA,
        )
    op.create_index("ix_conversations_pinned_at", "conversations", ["pinned_at"], schema=SCHEMA)
    op.create_index("ix_conversations_group_id", "conversations", ["group_id"], schema=SCHEMA)

    # 先迁存量数据，再收紧列默认值；旧值 portal 已不在设置枚举内。
    op.execute(
        f"UPDATE {USER_SETTINGS} SET default_landing_page = 'chat' "
        "WHERE default_landing_page = 'portal'"
    )
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("user_settings", schema=SCHEMA) as batch:
            batch.alter_column(
                "default_landing_page",
                existing_type=sa.String(30),
                existing_nullable=False,
                server_default="chat",
            )
    else:
        op.alter_column(
            "user_settings",
            "default_landing_page",
            existing_type=sa.String(30),
            existing_nullable=False,
            server_default="chat",
            schema=SCHEMA,
        )


def downgrade() -> None:
    """回滚：删分组列与分组表，列默认恢复 portal；已迁为 chat 的存量值保留。

    旧版本枚举同时接受 portal 与 chat，因此不反向改写用户数据，避免把用户
    主动选择的 chat 误改回 portal。
    """
    op.drop_index("ix_conversations_group_id", table_name="conversations", schema=SCHEMA)
    op.drop_index("ix_conversations_pinned_at", table_name="conversations", schema=SCHEMA)
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("conversations", schema=SCHEMA) as batch:
            batch.drop_constraint(GROUP_FK_NAME, type_="foreignkey")
            batch.drop_column("group_id")
            batch.drop_column("pinned_at")
    else:
        op.drop_constraint(GROUP_FK_NAME, "conversations", type_="foreignkey", schema=SCHEMA)
        op.drop_column("conversations", "group_id", schema=SCHEMA)
        op.drop_column("conversations", "pinned_at", schema=SCHEMA)
    op.drop_index(
        "ix_conversation_groups_user_id", table_name="conversation_groups", schema=SCHEMA
    )
    op.drop_table("conversation_groups", schema=SCHEMA)

    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table("user_settings", schema=SCHEMA) as batch:
            batch.alter_column(
                "default_landing_page",
                existing_type=sa.String(30),
                existing_nullable=False,
                server_default="portal",
            )
    else:
        op.alter_column(
            "user_settings",
            "default_landing_page",
            existing_type=sa.String(30),
            existing_nullable=False,
            server_default="portal",
            schema=SCHEMA,
        )
