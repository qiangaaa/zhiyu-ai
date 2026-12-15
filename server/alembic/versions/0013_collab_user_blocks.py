"""协作好友屏蔽关系。

Revision ID: 0013_collab_user_blocks
Revises: 0012_collab_friend_requests
"""
from alembic import op
import sqlalchemy as sa

from app.core.config import settings

revision = "0013_collab_user_blocks"
down_revision = "0012_collab_friend_requests"
branch_labels = None
depends_on = None
SCHEMA = settings.db_schema
USERS = f"{SCHEMA}.users" if SCHEMA else "users"


def upgrade() -> None:
    """执行升级迁移。"""
    op.create_table(
        "user_blocks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("blocker_id", sa.String(36), nullable=False),
        sa.Column("blocked_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["blocker_id"], [f"{USERS}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["blocked_id"], [f"{USERS}.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("blocker_id", "blocked_id", name="uq_user_blocks_pair"),
        schema=SCHEMA,
    )
    op.create_index("ix_user_blocks_blocker_id", "user_blocks", ["blocker_id"], schema=SCHEMA)
    op.create_index("ix_user_blocks_blocked_id", "user_blocks", ["blocked_id"], schema=SCHEMA)


def downgrade() -> None:
    """执行回滚迁移。"""
    op.drop_index("ix_user_blocks_blocked_id", table_name="user_blocks", schema=SCHEMA)
    op.drop_index("ix_user_blocks_blocker_id", table_name="user_blocks", schema=SCHEMA)
    op.drop_table("user_blocks", schema=SCHEMA)
