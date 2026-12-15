"""S2：检索元数据——切片出处与引用得分。

Revision ID: 0009_retrieval_meta
Revises: 0008_session_kind

只加列与默认值，不改既有列，可回滚。
section_path 用 Text 而非 String(n)：达梦默认按字节计长，中文章节标题易超限。
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0009_retrieval_meta"
down_revision = "0008_session_kind"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    op.add_column(
        "document_chunks",
        sa.Column("section_path", sa.Text(), nullable=False, server_default=""),
        schema=SCHEMA,
    )
    op.add_column(
        "document_chunks",
        sa.Column("char_start", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "document_chunks",
        sa.Column("char_end", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "document_chunks",
        sa.Column("content_type", sa.String(16), nullable=False, server_default="text"),
        schema=SCHEMA,
    )
    op.add_column(
        "message_references",
        sa.Column("score", sa.Float(), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("message_references", "score", schema=SCHEMA)
    op.drop_column("document_chunks", "content_type", schema=SCHEMA)
    op.drop_column("document_chunks", "char_end", schema=SCHEMA)
    op.drop_column("document_chunks", "char_start", schema=SCHEMA)
    op.drop_column("document_chunks", "section_path", schema=SCHEMA)
