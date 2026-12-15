"""应用入口：注册路由、异常处理器与启动检查。"""
import logging
from sqlalchemy import text

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.cache import redis_client
from app.core.config import settings
from app.core.database import get_session_factory
from app.core.responses import BizError

logger = logging.getLogger("zhiyu")


def _configure_app_logging() -> None:
    """给应用 logger 配置 handler 与级别，使 zhiyu.* 的 info 日志可见。

    uvicorn 只配置自己的三个 logger，Python 默认 root 为 WARNING 且无 handler，
    因此 logger.info（如上下文预算裁剪）默认被丢弃。这里只设置 zhiyu 这棵树，
    不碰 root，避免干扰 uvicorn 的日志；重复导入时幂等，不重复挂 handler。
    """
    logger.setLevel(settings.log_level.upper())
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"
        ))
        logger.addHandler(handler)
    # 保留默认 propagate=True：uvicorn 的 root 无 handler 不会重复输出；
    # pytest 的 caplog 挂在 root 上，需要传播才能捕获到日志做断言。


_configure_app_logging()

app = FastAPI(
    title="知语 AI API", version="0.1.0",
    docs_url=None if settings.app_env == "production" else "/docs",
    openapi_url=None if settings.app_env == "production" else "/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(BizError)
async def biz_error_handler(_request: Request, exc: BizError):
    """把业务异常转成统一错误响应。"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message, "data": None},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    """把参数校验异常转成 422 响应。"""
    return JSONResponse(
        status_code=422,
        content={"code": 422, "message": "请求参数不正确", "data": jsonable_encoder(exc.errors())},
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(_request: Request, exc: Exception):
    """兜底处理器，记录日志并返回通用错误，避免泄漏内部细节。"""
    logger.exception("unhandled error on %s %s", _request.method, _request.url.path)
    return JSONResponse(
        status_code=500,
        content={"code": 500, "message": "服务器内部错误", "data": None},
    )


@app.get("/health", include_in_schema=False)
def health():
    """健康检查：数据库、Redis 与嵌入模式。"""
    checks: dict[str, str] = {}
    try:
        with get_session_factory()() as db:
            db.execute(text("SELECT 1"))
        checks["db"] = "up"
    except Exception:
        checks["db"] = "down"
    try:
        redis_client.ping()
        checks["redis"] = "up"
    except Exception:
        checks["redis"] = "down"
    healthy = all(value == "up" for value in checks.values())
    checks["embedding"] = "fake" if settings.embedding_fallback else "real"
    # K2：暴露检索模式，便于区分当前是纯向量还是混合（+rerank）。
    checks["retrieval_mode"] = (
        "hybrid+rerank" if settings.hybrid_enabled and settings.rerank_enabled
        else "hybrid" if settings.hybrid_enabled else "dense"
    )
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "code": 0 if healthy else 503,
            "message": "ok" if healthy else "degraded",
            "data": checks,
        },
    )


app.include_router(api_router)
