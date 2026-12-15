"""S2：会话加 kind 字段，严格区分工作室/通用会话。

Revision ID: 0008_session_kind
Revises: 0007_conversation_nullable
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0008_session_kind"
down_revision = "0007_conversation_nullable"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
TABLE = f"{SCHEMA}.conversations" if SCHEMA else "conversations"


def upgrade() -> None:
    """存量 assistant_id IS NULL 的会话回填为 general。

    这些会话在 P3 上线后本来就出现在通用列表里，回填 general 保持可见历史；
    新建工作室会话由 ORM 默认写 studio，应用删除后 kind 不变，不再混入通用列表。
    """
    op.add_column(
        "conversations",
        sa.Column("kind", sa.String(16), nullable=False, server_default="studio"),
        schema=SCHEMA,
    )
    op.execute(f"UPDATE {TABLE} SET kind = 'general' WHERE assistant_id IS NULL")
    op.create_index(
        op.f("ix_conversations_kind"), "conversations", ["kind"], unique=False, schema=SCHEMA
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_conversations_kind"), table_name="conversations", schema=SCHEMA)
    op.drop_column("conversations", "kind", schema=SCHEMA)
