"""通用对话单位知识：分类表 + 不可登录的系统账号。

Revision ID: 0010_general_kb
Revises: 0009_retrieval_meta

系统账号只作内部知识库的 owner，不写真实人员信息、不可登录、不发通知。
分类不预置，由管理员在页面上创建。
"""
from alembic import context, op
import sqlalchemy as sa

from app.core.config import settings

revision = "0010_general_kb"
down_revision = "0009_retrieval_meta"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
TABLE = f"{SCHEMA}.general_kb_categories" if SCHEMA else "general_kb_categories"
USERS = f"{SCHEMA}.users" if SCHEMA else "users"
SYSTEM_ID = "00000000-0000-0000-0000-000000000001"
SYSTEM_NAME = "__system_general_kb__"


def upgrade() -> None:
    op.create_table(
        "general_kb_categories",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column("route_rules", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("kb_id", sa.String(36), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["kb_id"], [f"{SCHEMA}.knowledge_bases.id" if SCHEMA else "knowledge_bases.id"],
                                ondelete="SET NULL"),
        schema=SCHEMA,
    )
    op.create_index(
        op.f("ix_general_kb_categories_kb_id"), "general_kb_categories", ["kb_id"], schema=SCHEMA
    )
    # 幂等插入，分两种模式：
    # - 在线（bind 存在）：Python 先查后插。达梦按 Oracle 口径可能要求 FROM DUAL，
    #   无 FROM 的 SELECT 有上线风险，所以不生成 WHERE NOT EXISTS 给它。
    # - 离线（--sql，bind 为 None）：输出幂等 INSERT ... SELECT ... WHERE NOT EXISTS。
    #   PG 与 SQLite 都支持无 FROM 的 SELECT，生成的脚本可直接审阅执行。
    bind = op.get_bind()
    if context.is_offline_mode():
        op.execute(sa.text(
            f"INSERT INTO {USERS} "
            "(id, username, display_name, password_hash, role, status, created_at) "
            f"SELECT '{SYSTEM_ID}', '{SYSTEM_NAME}', '系统内部知识库', '!disabled!', "
            f"'system', 'disabled', CURRENT_TIMESTAMP "
            f"WHERE NOT EXISTS (SELECT 1 FROM {USERS} WHERE username = '{SYSTEM_NAME}')"
        ))
    else:
        exists = bind.execute(
            sa.text(f"SELECT 1 FROM {USERS} WHERE username = :name"),
            {"name": SYSTEM_NAME},
        ).first()
        if exists is None:
            bind.execute(
                sa.text(
                    f"INSERT INTO {USERS} "
                    "(id, username, display_name, password_hash, role, status, created_at) "
                    "VALUES (:id, :name, '系统内部知识库', '!disabled!', 'system', 'disabled', CURRENT_TIMESTAMP)"
                ),
                {"id": SYSTEM_ID, "name": SYSTEM_NAME},
            )


def downgrade() -> None:
    """注意：删除系统账号会 CASCADE 清掉其内部 KB 与文档，属数据销毁操作。"""
    op.execute(
        sa.text(f"DELETE FROM {USERS} WHERE username = :name"),
        {"name": SYSTEM_NAME},
    )
    op.drop_index(op.f("ix_general_kb_categories_kb_id"), table_name="general_kb_categories", schema=SCHEMA)
    op.drop_table("general_kb_categories", schema=SCHEMA)
