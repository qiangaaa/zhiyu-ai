"""Guardrails + intranet identity fields (email removed).

Revision ID: 0002_guardrails
Revises: 0001_init
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0002_guardrails"
down_revision = "0001_init"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
PREFIX = f"{SCHEMA}." if SCHEMA else ""


def upgrade() -> None:
    # Guardrail: session version, invalidated on password reset.
    with op.batch_alter_table("users", schema=SCHEMA) as batch:
        batch.add_column(sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))

    # Audit trail for admin actions.
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_name", sa.String(64), nullable=False),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("target_type", sa.String(40), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=True),
        sa.Column("detail", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("ip", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], schema=SCHEMA)
    op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"], schema=SCHEMA)

    # D-10/G6: offline intranet has no mail delivery. `email` was never created
    # in 0001; add identity fields that are actually useful to a local admin.
    with op.batch_alter_table("users", schema=SCHEMA) as batch:
        batch.add_column(sa.Column("department", sa.String(80)))
        batch.add_column(sa.Column("employee_no", sa.String(32)))
        batch.add_column(sa.Column("phone_ext", sa.String(20)))
    op.create_index("ix_users_employee_no", "users", ["employee_no"], unique=True, schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_users_employee_no", table_name="users", schema=SCHEMA)
    with op.batch_alter_table("users", schema=SCHEMA) as batch:
        batch.drop_column("phone_ext")
        batch.drop_column("employee_no")
        batch.drop_column("department")

    op.drop_index("ix_audit_logs_actor_id", table_name="audit_logs", schema=SCHEMA)
    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs", schema=SCHEMA)
    op.drop_table("audit_logs", schema=SCHEMA)
    with op.batch_alter_table("users", schema=SCHEMA) as batch:
        batch.drop_column("token_version")
