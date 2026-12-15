"""P0 base tables.

Revision ID: 0001_init
Revises:
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings


revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
PREFIX = f"{SCHEMA}." if SCHEMA else ""


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(80), nullable=False),
        # No `email`: offline intranet has no mail delivery (D-10).
        # Intranet identity fields (department/employee_no/phone_ext) are added in 0002.
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("role", sa.String(20), nullable=False, server_default="member"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("security_question", sa.String(255)),
        sa.Column("security_answer_hash", sa.String(512)),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("username"),
        schema=SCHEMA,
    )
    op.create_index("ix_users_username", "users", ["username"], schema=SCHEMA)
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("theme", sa.String(20), nullable=False, server_default="system"),
        sa.Column("language", sa.String(20), nullable=False, server_default="zh-CN"),
        sa.Column("default_landing_page", sa.String(30), nullable=False, server_default="portal"),
        sa.Column("notification_config", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, server_default="本地工作区"),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_workspaces_owner_id", "workspaces", ["owner_id"], schema=SCHEMA)
    op.create_table(
        "model_providers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("api_key_encrypted", sa.String(1024)),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("name"),
        schema=SCHEMA,
    )
    op.create_table(
        "models",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider_id", sa.String(36), sa.ForeignKey(f"{PREFIX}model_providers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model_name", sa.String(160), nullable=False),
        sa.Column("capability", sa.String(30), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("params", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("provider_id", "model_name", "capability"),
        schema=SCHEMA,
    )
    op.create_index("ix_models_provider_id", "models", ["provider_id"], schema=SCHEMA)
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey(f"{PREFIX}users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("read", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table("notifications", schema=SCHEMA)
    op.drop_table("models", schema=SCHEMA)
    op.drop_table("model_providers", schema=SCHEMA)
    op.drop_table("workspaces", schema=SCHEMA)
    op.drop_table("user_settings", schema=SCHEMA)
    op.drop_table("users", schema=SCHEMA)
