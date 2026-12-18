"""文档级嵌入模型快照，用于安全刷新知识库索引标记。

Revision ID: 0018_document_embedding_snapshot
Revises: 0017_attachment_outline_usage
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0018_document_embedding_snapshot"
down_revision = "0017_attachment_outline_usage"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    """升级：记录每个文档成功建立索引时使用的嵌入模型与维度（旧文档保持 NULL）。"""
    op.add_column("documents", sa.Column("embedding_model", sa.String(160), nullable=True), schema=SCHEMA)
    op.add_column("documents", sa.Column("embedding_dim", sa.Integer(), nullable=True), schema=SCHEMA)


def downgrade() -> None:
    """回滚：删除文档级模型快照列。"""
    with op.batch_alter_table("documents", schema=SCHEMA) as batch:
        batch.drop_column("embedding_dim")
        batch.drop_column("embedding_model")
