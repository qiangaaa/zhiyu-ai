"""对话附件表：支持会话中上传文件/图片并绑定到用户消息。

Revision ID: 0015_chat_attachments
Revises: 0014_general_session_workspace
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0015_chat_attachments"
down_revision = "0014_general_session_workspace"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
USERS = f"{SCHEMA}.users" if SCHEMA else "users"
CONVERSATIONS = f"{SCHEMA}.conversations" if SCHEMA else "conversations"
MESSAGES = f"{SCHEMA}.messages" if SCHEMA else "messages"


def upgrade() -> None:
    """升级：新建 chat_attachments 表及用户/会话/消息索引。"""
    op.create_table(
        "chat_attachments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("conversation_id", sa.String(36), nullable=True),
        sa.Column("message_id", sa.String(36), nullable=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False, server_default="application/octet-stream"),
        sa.Column("kind", sa.String(16), nullable=False, server_default="file"),
        sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("storage_path", sa.String(500), nullable=False),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], [f"{USERS}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], [f"{CONVERSATIONS}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], [f"{MESSAGES}.id"], ondelete="CASCADE"),
        schema=SCHEMA,
    )
    op.create_index("ix_chat_attachments_user_id", "chat_attachments", ["user_id"], schema=SCHEMA)
    op.create_index(
        "ix_chat_attachments_conversation_id", "chat_attachments", ["conversation_id"], schema=SCHEMA
    )
    op.create_index(
        "ix_chat_attachments_message_id", "chat_attachments", ["message_id"], schema=SCHEMA
    )


def downgrade() -> None:
    """回滚：删除对话附件表及其索引（磁盘文件由清理逻辑单独处理）。"""
    op.drop_index("ix_chat_attachments_message_id", table_name="chat_attachments", schema=SCHEMA)
    op.drop_index("ix_chat_attachments_conversation_id", table_name="chat_attachments", schema=SCHEMA)
    op.drop_index("ix_chat_attachments_user_id", table_name="chat_attachments", schema=SCHEMA)
    op.drop_table("chat_attachments", schema=SCHEMA)
