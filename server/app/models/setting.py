"""用户偏好设置表。"""
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import JSONText, TimestampMixin


class UserSettings(TimestampMixin, Base):
    """主题、语言与默认落地页。"""
    __tablename__ = "user_settings"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    theme: Mapped[str] = mapped_column(String(20), default="system")
    language: Mapped[str] = mapped_column(String(20), default="zh-CN")
    default_landing_page: Mapped[str] = mapped_column(String(30), default="portal")
    notification_config: Mapped[dict] = mapped_column(JSONText(), default=dict)
