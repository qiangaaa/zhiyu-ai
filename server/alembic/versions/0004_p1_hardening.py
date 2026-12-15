"""P1 hardening: text_page_count + task_records.doc_id index.

Revision ID: 0004_p1_hardening
Revises: 0003_p1_kb
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0004_p1_hardening"
down_revision = "0003_p1_kb"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    with op.batch_alter_table("documents", schema=SCHEMA) as batch:
        batch.add_column(sa.Column("text_page_count", sa.Integer()))
    op.create_index("ix_task_records_doc_id", "task_records", ["doc_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_task_records_doc_id", table_name="task_records", schema=SCHEMA)
    with op.batch_alter_table("documents", schema=SCHEMA) as batch:
        batch.drop_column("text_page_count")
