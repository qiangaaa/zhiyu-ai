"""P2：应用、会话与对话记忆六张表。

Revision ID: 0006_p2
Revises: 0005_registration
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0006_p2"
down_revision = "0005_registration"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
PREFIX = f"{SCHEMA}." if SCHEMA else ""


def upgrade() -> None:
    # 应用：owner 私有，config.model_params 存参数覆盖。
    op.create_table(
        "assistants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey(f"{PREFIX}workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(500)),
        sa.Column("system_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("variables", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("model_id", sa.String(36), sa.ForeignKey(f"{PREFIX}models.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("config", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_assistants_owner", "assistants", ["owner_id"], schema=SCHEMA)
    op.create_index("ix_assistants_owner_status", "assistants", ["owner_id", "status"], schema=SCHEMA)

    # 应用与知识库的绑定关系；本期仅允许绑定 owner 自己的库。
    op.create_table(
        "assistant_kb_bindings",
        sa.Column("assistant_id", sa.String(36), sa.ForeignKey(f"{PREFIX}assistants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kb_id", sa.String(36), sa.ForeignKey(f"{PREFIX}knowledge_bases.id", ondelete="CASCADE"), primary_key=True),
        schema=SCHEMA,
    )

    # 会话：session_id 就是本表 id；summary 为当前生效摘要。
    op.create_table(
        "conversations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), nullable=False),
        # 允许为空：应用删除后会话保留，assistant_id 置空表示"应用已删除"。
        sa.Column("assistant_id", sa.String(36), sa.ForeignKey(f"{PREFIX}assistants.id", ondelete="SET NULL")),
        sa.Column("title", sa.String(100), nullable=False, server_default="新会话"),
        sa.Column("summary", sa.Text()),
        sa.Column("summary_up_to", sa.String(36)),
        sa.Column("summary_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_active_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_conversations_user", "conversations", ["user_id"], schema=SCHEMA)
    op.create_index("ix_conversations_user_active", "conversations", ["user_id", "last_active_at"], schema=SCHEMA)
    op.create_index("ix_conversations_assistant", "conversations", ["assistant_id"], schema=SCHEMA)

    # 消息：role 放宽到 tool、tool_calls 字段为二期 Agent 预留，本期恒 null。
    op.create_table(
        "messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey(f"{PREFIX}conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("reasoning_content", sa.Text()),
        sa.Column("token_usage", sa.Text()),
        sa.Column("is_debug", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_compacted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("params_snapshot", sa.Text()),
        sa.Column("tool_calls", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_messages_conversation", "messages", ["conversation_id"], schema=SCHEMA)
    op.create_index("ix_messages_conversation_created", "messages", ["conversation_id", "created_at"], schema=SCHEMA)

    # 摘要版本：可回溯，回答"摘要什么时候变了"。
    op.create_table(
        "conversation_summaries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey(f"{PREFIX}conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("covered_up_to", sa.String(36), nullable=False),
        sa.Column("token_usage", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_summaries_conversation", "conversation_summaries", ["conversation_id"], schema=SCHEMA)
    op.create_index("ix_summaries_conversation_created", "conversation_summaries", ["conversation_id", "created_at"], schema=SCHEMA)

    # 引用溯源：filename 与 snippet 是快照，文档删掉后引用仍可读。
    op.create_table(
        "message_references",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("message_id", sa.String(36), sa.ForeignKey(f"{PREFIX}messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", sa.String(36)),
        sa.Column("chunk_id", sa.String(36)),
        sa.Column("page_no", sa.Integer()),
        sa.Column("snippet", sa.Text(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_refs_message", "message_references", ["message_id"], schema=SCHEMA)


def downgrade() -> None:
    """按外键依赖倒序删表。"""
    op.drop_table("message_references", schema=SCHEMA)
    op.drop_table("conversation_summaries", schema=SCHEMA)
    op.drop_table("messages", schema=SCHEMA)
    op.drop_table("conversations", schema=SCHEMA)
    op.drop_table("assistant_kb_bindings", schema=SCHEMA)
    op.drop_table("assistants", schema=SCHEMA)
