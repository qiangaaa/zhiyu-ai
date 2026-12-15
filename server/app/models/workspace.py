"""工作区表：一期每用户一个本地工作区。"""
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import IdMixin, TimestampMixin


class Workspace(IdMixin, TimestampMixin, Base):
    """用户工作区。"""
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(100), default="本地工作区")
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
