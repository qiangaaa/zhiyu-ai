"""后续阶段接口的统一占位响应。"""
from fastapi import APIRouter, Request

from app.core.responses import BizError


router = APIRouter(tags=["future"])


@router.api_route("/{future_path:path}", methods=["GET", "POST", "PATCH", "PUT", "DELETE"], include_in_schema=False)
async def not_implemented(future_path: str, request: Request):
    """未匹配的路径统一返回 404。

    P3 收口：sessions/tasks 已在 P2/P3 落地，charts 按决策移除，
    已实现模块的未知子路径不应再误报「后续阶段开放」(501)。
    若将来确有未实现模块，在此登记其首段路径即可恢复 501。
    """
    future_modules: set[str] = set()
    first_segment = future_path.split("/", 1)[0]
    if first_segment in future_modules:
        raise BizError(501, "该功能将在后续阶段开放")
    raise BizError(404, "接口不存在")
