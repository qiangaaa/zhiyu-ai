"""附件章节标题与消息附件使用记录。

Revision ID: 0017_attachment_outline_usage
Revises: 0016_chat_attachment_chunks
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0017_attachment_outline_usage"
down_revision = "0016_chat_attachment_chunks"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    """升级：分片保存章节标题；消息保存本轮已用/未用片段记录。"""
    op.add_column(
        "chat_attachment_chunks",
        sa.Column("section_title", sa.Text(), nullable=False, server_default=""),
        schema=SCHEMA,
    )
    op.add_column("messages", sa.Column("attachment_context", sa.Text(), nullable=True), schema=SCHEMA)


def downgrade() -> None:
    """回滚：移除消息附件使用记录与分片章节标题。"""
    with op.batch_alter_table("messages", schema=SCHEMA) as batch:
        batch.drop_column("attachment_context")
    with op.batch_alter_table("chat_attachment_chunks", schema=SCHEMA) as batch:
        batch.drop_column("section_title")
