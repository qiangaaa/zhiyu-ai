"""模型供应商与模型目录。"""
from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import IdMixin, JSONText, TimestampMixin


class ModelProvider(IdMixin, TimestampMixin, Base):
    """模型供应商：地址、加密密钥与启用状态。"""
    __tablename__ = "model_providers"

    name: Mapped[str] = mapped_column(String(80), unique=True)
    base_url: Mapped[str] = mapped_column(String(500))
    api_key_encrypted: Mapped[str | None] = mapped_column(String(1024))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class Model(IdMixin, TimestampMixin, Base):
    """可用模型：能力、别名与默认参数。"""
    __tablename__ = "models"
    __table_args__ = (UniqueConstraint("provider_id", "model_name", "capability"),)

    provider_id: Mapped[str] = mapped_column(ForeignKey("model_providers.id", ondelete="CASCADE"), index=True)
    model_name: Mapped[str] = mapped_column(String(160))
    capability: Mapped[str] = mapped_column(String(30))
    display_name: Mapped[str] = mapped_column(String(160))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    params: Mapped[dict] = mapped_column(JSONText(), default=dict)
