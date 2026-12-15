"""协作好友申请与好友关系。

Revision ID: 0012_collab_friend_requests
Revises: 0011_system_notices
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0012_collab_friend_requests"
down_revision = "0011_system_notices"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema


def upgrade() -> None:
    """执行升级迁移。"""
    op.create_table(
        "friend_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("from_user_id", sa.String(36), nullable=False),
        sa.Column("to_user_id", sa.String(36), nullable=False),
        sa.Column("message", sa.String(200), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["from_user_id"], [f"{SCHEMA}.users.id" if SCHEMA else "users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["to_user_id"], [f"{SCHEMA}.users.id" if SCHEMA else "users.id"], ondelete="CASCADE"),
        schema=SCHEMA,
    )
    op.create_index("ix_friend_requests_from_user_id", "friend_requests", ["from_user_id"], schema=SCHEMA)
    op.create_index("ix_friend_requests_to_user_id", "friend_requests", ["to_user_id"], schema=SCHEMA)
    op.create_index(
        "ix_friend_requests_to_status_created", "friend_requests",
        ["to_user_id", "status", "created_at"], schema=SCHEMA,
    )
    op.create_index(
        "ix_friend_requests_from_status_created", "friend_requests",
        ["from_user_id", "status", "created_at"], schema=SCHEMA,
    )

    op.create_table(
        "friendships",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_a_id", sa.String(36), nullable=False),
        sa.Column("user_b_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_a_id"], [f"{SCHEMA}.users.id" if SCHEMA else "users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_b_id"], [f"{SCHEMA}.users.id" if SCHEMA else "users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_a_id", "user_b_id", name="uq_friendships_pair"),
        schema=SCHEMA,
    )
    op.create_index("ix_friendships_user_a_id", "friendships", ["user_a_id"], schema=SCHEMA)
    op.create_index("ix_friendships_user_b_id", "friendships", ["user_b_id"], schema=SCHEMA)


def downgrade() -> None:
    """执行回滚迁移。"""
    op.drop_index("ix_friendships_user_b_id", table_name="friendships", schema=SCHEMA)
    op.drop_index("ix_friendships_user_a_id", table_name="friendships", schema=SCHEMA)
    op.drop_table("friendships", schema=SCHEMA)
    op.drop_index("ix_friend_requests_from_status_created", table_name="friend_requests", schema=SCHEMA)
    op.drop_index("ix_friend_requests_to_status_created", table_name="friend_requests", schema=SCHEMA)
    op.drop_index("ix_friend_requests_to_user_id", table_name="friend_requests", schema=SCHEMA)
    op.drop_index("ix_friend_requests_from_user_id", table_name="friend_requests", schema=SCHEMA)
    op.drop_table("friend_requests", schema=SCHEMA)
