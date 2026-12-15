"""系统公告表：管理员维护与发布，登录用户读取已发布公告。

Revision ID: 0011_system_notices
Revises: 0010_general_kb
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0011_system_notices"
down_revision = "0010_general_kb"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
USERS = f"{SCHEMA}.users" if SCHEMA else "users"


def upgrade() -> None:
    op.create_table(
        "system_notices",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("category", sa.String(20), nullable=False, server_default="update"),
        sa.Column("summary", sa.String(500), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("published", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["created_by"], [f"{USERS}.id" if SCHEMA else "users.id"], ondelete="SET NULL"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_system_notices_published", "system_notices", ["published"], schema=SCHEMA
    )

    # 迁移现有的三条前端示例通告，避免升级后系统通告区域变空；管理员可继续编辑/删除。
    table = sa.table(
        "system_notices",
        sa.column("id", sa.String),
        sa.column("title", sa.String),
        sa.column("category", sa.String),
        sa.column("summary", sa.String),
        sa.column("content", sa.Text),
        sa.column("pinned", sa.Boolean),
        sa.column("published", sa.Boolean),
        sa.column("published_at", sa.DateTime),
        sa.column("created_by", sa.String),
        sa.column("created_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
        schema=SCHEMA,
    )
    now = datetime(2026, 12, 15, 1, 0)
    op.bulk_insert(table, [
        {
            "id": "notice-thinking-fix",
            "title": "通用对话深度思考问题修复已发布",
            "category": "update",
            "summary": "修复 qwen4 深度思考识别、关闭开关仍输出思考内容、思考后空白等问题。",
            "content": (
                "本次更新修复了通用对话的以下问题：\n\n"
                "1. qwen4 系列模型现在可以正确识别深度思考能力，开启后模型会先输出思考过程再回答。\n"
                "2. 关闭深度思考时，系统会显式要求模型不进入思考模式，也不会展示或保存思考内容。\n"
                "3. 思考过程较长时会提高输出预算；如果仍然耗尽预算、只产生思考没有最终回答，会给出明确提示，不再显示空白。\n\n"
                "如模型名称不是 qwen4 系列，可在「设置 → 模型管理」中手动开启该模型的深度思考能力。"
            ),
            "pinned": True,
            "published": True,
            "published_at": now,
            "created_by": None,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "notice-maintenance",
            "title": "计划停机维护通知",
            "category": "maintenance",
            "summary": "本周五 22:00–23:00 进行数据库备份与索引维护。",
            "content": (
                "维护时间：2026-12-18（周五）22:00–23:00。\n"
                "维护内容：数据库备份、知识库索引核对与服务重启。\n"
                "影响范围：维护期间系统暂时无法访问，正在进行的对话/任务可能被中断。\n\n"
                "请提前保存重要内容，避开维护时段发起长任务。维护完成后服务会自动恢复，无需手动操作。"
            ),
            "pinned": False,
            "published": True,
            "published_at": now,
            "created_by": None,
            "created_at": now,
            "updated_at": now,
        },
        {
            "id": "notice-hybrid",
            "title": "知识库默认启用混合检索",
            "category": "info",
            "summary": "向量检索与关键词检索同时生效，精确词条召回效果更好。",
            "content": (
                "知识库检索已默认启用混合检索（向量 + 关键词）。\n\n"
                "如果发现旧知识库对原文词条召回不足，建议在知识库页面执行一次「重建索引」，并确认嵌入模型为 bge-m3（1024 维）。\n\n"
                "如只想使用纯向量检索，可由管理员在服务器环境变量中将 HYBRID_ENABLED 设为 false 后重启服务。"
            ),
            "pinned": False,
            "published": True,
            "published_at": now,
            "created_by": None,
            "created_at": now,
            "updated_at": now,
        },
    ])


def downgrade() -> None:
    op.drop_index("ix_system_notices_published", table_name="system_notices", schema=SCHEMA)
    op.drop_table("system_notices", schema=SCHEMA)
