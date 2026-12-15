"""修正 0006：conversations.assistant_id 需可空，应用删除后会话才能保留。

Revision ID: 0007_conversation_nullable
Revises: 0006_p2
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0007_conversation_nullable"
down_revision = "0006_p2"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    """SQLite 用 batch 重建表，达梦直接改列。"""
    if settings.is_sqlite:
        with op.batch_alter_table("conversations", schema=SCHEMA) as batch:
            batch.alter_column("assistant_id", existing_type=sa.String(36), nullable=True)
    else:
        op.alter_column(
            "conversations", "assistant_id", existing_type=sa.String(36),
            nullable=True, schema=SCHEMA,
        )


def downgrade() -> None:
    """回退前需先把空值回填，否则违反非空约束。"""
    table = f"{SCHEMA}.conversations" if SCHEMA else "conversations"
    op.execute(f"DELETE FROM {table} WHERE assistant_id IS NULL")
    if settings.is_sqlite:
        with op.batch_alter_table("conversations", schema=SCHEMA) as batch:
            batch.alter_column("assistant_id", existing_type=sa.String(36), nullable=False)
    else:
        op.alter_column(
            "conversations", "assistant_id", existing_type=sa.String(36),
            nullable=False, schema=SCHEMA,
        )
