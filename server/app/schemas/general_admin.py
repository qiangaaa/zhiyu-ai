"""通用对话内部知识管理端请求/响应结构。"""
from pydantic import BaseModel, Field, field_validator

from app.core.db_limits import check_db_bytes as _check_db_bytes


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=500)
    route_rules: list[str] = Field(default_factory=list)
    enabled: bool = True
    priority: int = 0

    @field_validator("name")
    @classmethod
    def name_bytes(cls, value: str) -> str:
        return _check_db_bytes(value, 60, "分类名称") or value

    @field_validator("description")
    @classmethod
    def description_bytes(cls, value: str) -> str:
        return _check_db_bytes(value, 500, "分类描述") or value


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=500)
    route_rules: list[str] | None = None
    enabled: bool | None = None
    priority: int | None = None

    @field_validator("name")
    @classmethod
    def name_bytes(cls, value: str | None) -> str | None:
        return _check_db_bytes(value, 60, "分类名称")

    @field_validator("description")
    @classmethod
    def description_bytes(cls, value: str | None) -> str | None:
        return _check_db_bytes(value, 500, "分类描述")


class CategoryOut(BaseModel):
    id: str
    name: str
    description: str
    route_rules: list[str]
    kb_id: str | None
    enabled: bool
    priority: int

    model_config = {"from_attributes": True}


class InternalKbCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    chunk_size: int = Field(default=500, ge=100, le=2000)
    chunk_overlap: int = Field(default=50, ge=0, le=500)

    @field_validator("name")
    @classmethod
    def name_bytes(cls, value: str) -> str:
        return _check_db_bytes(value, 120, "知识库名称") or value

    @field_validator("description")
    @classmethod
    def description_bytes(cls, value: str) -> str:
        return _check_db_bytes(value, 500, "知识库描述") or value


class InternalKbPatch(BaseModel):
    """内部知识库切片参数修改：两项均可选，由接口按合并后的值校验重叠上限。"""

    chunk_size: int | None = Field(default=None, ge=100, le=2000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=500)
