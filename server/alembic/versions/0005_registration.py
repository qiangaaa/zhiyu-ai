"""Registration invites + app_settings (runtime switches).

Revision ID: 0005_registration
Revises: 0004_p1_hardening
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0005_registration"
down_revision = "0004_p1_hardening"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
PREFIX = f"{SCHEMA}." if SCHEMA else ""


def upgrade() -> None:
    op.create_table(
        "registration_invites",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("code_hint", sa.String(8), nullable=False),
        sa.Column("note", sa.String(120)),
        sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_registration_invites_code_hash", "registration_invites", ["code_hash"],
        unique=True, schema=SCHEMA,
    )

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("app_settings", schema=SCHEMA)
    op.drop_index("ix_registration_invites_code_hash", table_name="registration_invites", schema=SCHEMA)
    op.drop_table("registration_invites", schema=SCHEMA)
