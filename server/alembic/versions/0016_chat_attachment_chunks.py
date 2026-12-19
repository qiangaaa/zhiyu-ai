"""附件分片、摘要与图片压缩副本。

Revision ID: 0016_chat_attachment_chunks
Revises: 0015_chat_attachments
"""
from alembic import op
import logging
import sqlalchemy as sa
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger("zhiyu.migrations")

revision = "0016_chat_attachment_chunks"
down_revision = "0015_chat_attachments"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
ATTACHMENTS = f"{SCHEMA}.chat_attachments" if SCHEMA else "chat_attachments"


def upgrade() -> None:
    """升级：新增附件分片表，给附件补充摘要、分片数和模型压缩副本字段。"""
    op.create_table(
        "chat_attachment_chunks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("attachment_id", sa.String(36), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["attachment_id"], [ATTACHMENTS + ".id"], ondelete="CASCADE"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_chat_attachment_chunks_attachment_id", "chat_attachment_chunks",
        ["attachment_id"], schema=SCHEMA,
    )
    op.add_column("chat_attachments", sa.Column("summary", sa.Text(), nullable=True), schema=SCHEMA)
    op.add_column(
        "chat_attachments", sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "chat_attachments", sa.Column("model_storage_path", sa.String(500), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    """回滚：删除分片表/新增附件列，并清理降级后会失去引用的模型压缩图。

    此降级是破坏性的：分片正文、摘要、分片数会丢失，需要先备份数据库与
    uploads/chat 目录；模型压缩副本在降级后不再有字段引用，因此直接清理。
    """
    bind = op.get_bind()
    model_paths = list(bind.execute(sa.text(
        "select model_storage_path from chat_attachments where model_storage_path is not null"
    )).scalars().all())
    with op.batch_alter_table("chat_attachments", schema=SCHEMA) as batch:
        batch.drop_column("model_storage_path")
        batch.drop_column("chunk_count")
        batch.drop_column("summary")
    op.drop_index(
        "ix_chat_attachment_chunks_attachment_id", table_name="chat_attachment_chunks", schema=SCHEMA
    )
    op.drop_table("chat_attachment_chunks", schema=SCHEMA)
    root = Path(settings.upload_dir).resolve()
    for storage_key in model_paths:
        if not storage_key:
            continue
        try:
            candidate = (root / storage_key).resolve()
            if candidate.is_relative_to(root):
                candidate.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 Y7：文件清理失败只告警，不中断已完成的降级
            logger.warning("0016 降级清理模型压缩图失败：%s", storage_key, exc_info=True)
