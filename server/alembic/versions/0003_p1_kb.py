"""P1: knowledge bases, documents, chunks, task records.

Revision ID: 0003_p1_kb
Revises: 0002_guardrails
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0003_p1_kb"
down_revision = "0002_guardrails"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
PREFIX = f"{SCHEMA}." if SCHEMA else ""


def upgrade() -> None:
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500)),
        sa.Column("chunk_size", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("chunk_overlap", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("embedding_model", sa.String(160), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), nullable=False),
        sa.Column("doc_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_knowledge_bases_owner_id", "knowledge_bases", ["owner_id"], schema=SCHEMA)

    op.create_table(
        "documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kb_id", sa.String(36), sa.ForeignKey(f"{PREFIX}knowledge_bases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("storage_path", sa.String(500), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("mime_type", sa.String(120)),
        sa.Column("status", sa.String(20), nullable=False, server_default="uploading"),
        sa.Column("error_msg", sa.Text()),
        sa.Column("page_count", sa.Integer()),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_documents_kb_id", "documents", ["kb_id"], schema=SCHEMA)

    op.create_table(
        "document_chunks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey(f"{PREFIX}documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kb_id", sa.String(36), sa.ForeignKey(f"{PREFIX}knowledge_bases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("page_no", sa.Integer()),
        sa.Column("token_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embedding", sa.LargeBinary()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"], schema=SCHEMA)
    op.create_index("ix_document_chunks_kb_id", "document_chunks", ["kb_id"], schema=SCHEMA)

    op.create_table(
        "task_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("doc_id", sa.String(36)),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_msg", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_task_records_user_id", "task_records", ["user_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_task_records_user_id", table_name="task_records", schema=SCHEMA)
    op.drop_table("task_records", schema=SCHEMA)
    op.drop_index("ix_document_chunks_kb_id", table_name="document_chunks", schema=SCHEMA)
    op.drop_index("ix_document_chunks_document_id", table_name="document_chunks", schema=SCHEMA)
    op.drop_table("document_chunks", schema=SCHEMA)
    op.drop_index("ix_documents_kb_id", table_name="documents", schema=SCHEMA)
    op.drop_table("documents", schema=SCHEMA)
    op.drop_index("ix_knowledge_bases_owner_id", table_name="knowledge_bases", schema=SCHEMA)
    op.drop_table("knowledge_bases", schema=SCHEMA)
