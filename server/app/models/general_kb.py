"""通用对话的单位知识分类：由管理员动态维护，路由规则存在 JSONText 里。"""
from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import IdMixin, JSONText, TimestampMixin


class GeneralKbCategory(IdMixin, TimestampMixin, Base):
    """一个分类映射到一个内部知识库（owner 为系统账号）。

    route_rules 是 JSON 数组，元素为关键词或简化正则字符串；由管理员在
    通用对话的管理页里维护，不在迁移里预置分类。
    """
    __tablename__ = "general_kb_categories"

    name: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    route_rules: Mapped[list] = mapped_column(JSONText, default=list, server_default="[]")
    kb_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
