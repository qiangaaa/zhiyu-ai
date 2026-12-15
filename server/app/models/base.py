"""ORM 公共基类：ID 生成、时间戳与 JSON 文本类型。"""
import json
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def new_id() -> str:
    """生成 UUID 字符串主键。"""
    return str(uuid.uuid4())


class JSONText(TypeDecorator):
    """跨方言 JSON 存储：达梦与 SQLite 统一按文本保存。"""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """写入数据库前序列化为 JSON 字符串。"""
        return None if value is None else json.dumps(value, ensure_ascii=False)

    def process_result_value(self, value, dialect):
        return {} if value is None else json.loads(value)


class IdMixin:
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(), server_default=func.now(), onupdate=func.now())
