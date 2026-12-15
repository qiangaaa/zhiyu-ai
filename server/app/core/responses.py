"""统一响应封装：成功响应与业务异常。"""
from typing import Any


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """构造统一格式的成功响应 {code,message,data}。"""
    return {"code": 0, "message": message, "data": data}


class BizError(Exception):
    """业务异常，由全局处理器转成统一的错误响应。"""
    def __init__(self, status_code: int, message: str, code: int | None = None):
        """记录业务状态码与面向用户的中文错误信息。"""
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code if code is not None else status_code
