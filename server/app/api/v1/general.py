"""通用对话端点：无应用、无知识库的 SSE 对话（P3 W3）。

与工作室会话严格隔离——所有查询强制 kind='general'（S2），
拿工作室 session_id 调本模块一律 404，防止串话。
"""
import asyncio
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import Conversation, Message, MessageReference, User
from app.models.base import new_id
from app.schemas.assistant import MessageOut, SessionCreate, SessionPatch
from app.schemas.general import GeneralChatRequest
from app.services import chat_service, compact_service, conversation_service, sse
from app.services.audit_service import record as audit_record

router = APIRouter(prefix="/general", tags=["general"])

logger = logging.getLogger("zhiyu.general")

# 空闲补压缩最多等待 10 秒，超时直接跳过，不阻塞首字。
IDLE_COMPACT_TIMEOUT = 10


def _client_ip(request: Request) -> str:
    """提取客户端 IP 用于审计。"""
    return client_ip(request)


def _get_general_session(db: Session, session_id: str, user: User) -> Conversation:
    """按 ID 取通用会话；非本人或工作室会话一律 404（F3：共用实现）。"""
    return conversation_service.get_owned_session(
        db, session_id, user.id, conversation_service.KIND_GENERAL
    )


def _session_out(db: Session, conversation: Conversation) -> dict:
    """构造会话视图（F3：共用实现）。"""
    return conversation_service.session_out(db, conversation)


@router.post("/sessions")
def create_session(
    payload: SessionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """新建通用会话（assistant_id 为空），返回 session_id。"""
    conversation = Conversation(
        id=new_id(), user_id=user.id, assistant_id=None, kind="general",
        title=(payload.title or "新对话").strip()[:100],
    )
    db.add(conversation)
    audit_record(
        db, actor=user, action="general.session.create", target_type="session",
        target_id=conversation.id, ip=_client_ip(request),
    )
    db.commit()
    db.refresh(conversation)
    return ok(_session_out(db, conversation))


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """我的通用会话列表，按最近活跃倒序。"""
    rows = db.execute(
        select(Conversation).where(
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        ).order_by(Conversation.last_active_at.desc())
    ).scalars().all()
    return ok([_session_out(db, row) for row in rows])


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """通用会话的消息记录；引用只含文件名/页码，snippet 不下发。"""
    _get_general_session(db, session_id, user)
    rows = db.execute(
        select(Message)
        .where(Message.conversation_id == session_id)
        .order_by(Message.created_at.desc())
        .limit(limit)
    ).scalars().all()
    result = []
    for message in reversed(rows):
        data = MessageOut.model_validate(message).model_dump(mode="json")
        # R2：达梦堆表不保证返回顺序，显式按落库时间+ID 排，
        # 保证 [n] 编号与当时回答里的来源编号一致。
        refs = db.execute(
            select(MessageReference)
            .where(MessageReference.message_id == message.id)
            .order_by(MessageReference.created_at, MessageReference.id)
        ).scalars().all()
        # W3 审查 P0：流式 reference 带 index，历史回读必须按落库顺序补齐，
        # 否则刷新后所有引用都退化成 [1]。插入顺序即当时的编号顺序。
        data["references"] = [
            {
                "id": r.id, "index": i, "document_id": r.document_id,
                "chunk_id": r.chunk_id, "page_no": r.page_no,
                "snippet": "", "filename": r.filename,
            }
            for i, r in enumerate(refs, start=1)
        ]
        result.append(data)
    return ok(result)


@router.get("/sessions/{session_id}")
def get_session(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """通用会话详情（S2：通用会话的统一读入口）。"""
    return ok(_session_out(db, _get_general_session(db, session_id, user)))


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: str,
    payload: SessionPatch,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """通用会话改名。"""
    conversation = _get_general_session(db, session_id, user)
    conversation.title = payload.title.strip()[:100]
    audit_record(
        db, actor=user, action="general.session.rename", target_type="session",
        target_id=session_id, detail={"title": conversation.title}, ip=_client_ip(request),
    )
    db.commit()
    return ok(_session_out(db, conversation))


@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """删除通用会话及其消息、引用与摘要（F3：清理共用实现）。"""
    conversation = _get_general_session(db, session_id, user)
    audit_record(
        db, actor=user, action="general.session.delete", target_type="session",
        target_id=session_id, ip=_client_ip(request),
    )
    conversation_service.delete_session(db, conversation)
    db.commit()
    return ok(None)


@router.post("/sessions/{session_id}/chat")
async def chat(
    session_id: str,
    payload: GeneralChatRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    redis_client=Depends(get_redis),
):
    """通用对话 SSE；模型与深度思考能力在返回流之前前置校验。"""
    conversation = _get_general_session(db, session_id, user)
    model = chat_service.resolve_general_model(db, payload.model_id)
    chat_service.ensure_thinking_supported(model, payload.enable_thinking)

    if conversation.title == "新对话":
        conversation.title = payload.content.strip()[:30]
        db.commit()
    idle_compact = compact_service.needs_idle_compact(conversation)

    async def generate():
        """生成 SSE 流；流结束后触发后台压缩。"""
        if idle_compact:
            from sqlalchemy.orm import Session as SaSession

            with SaSession(bind=db.get_bind()) as compact_db:
                try:
                    await asyncio.wait_for(
                        compact_service.maybe_compact(
                            compact_db, session_id, redis_client, model_id=model.id
                        ),
                        timeout=IDLE_COMPACT_TIMEOUT,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("空闲补压缩跳过：%s", type(exc).__name__)
        try:
            async for frame in chat_service.stream_reply_general(
                db, conversation, model, payload.content, payload.enable_thinking
            ):
                yield frame
        except BizError as exc:
            # 已发出响应头，只能以 SSE error 事件告知用户具体原因。
            yield sse.event("error", {"message": exc.message})
        except Exception:  # noqa: BLE001
            logger.exception("通用对话流异常")
            yield sse.event("error", {"message": "服务异常，请稍后重试"})
        background_tasks.add_task(_run_compact, session_id, db.get_bind(), redis_client, model.id)

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _run_compact(session_id: str, bind, redis_client, model_id: str | None = None) -> None:
    """后台压缩入口：用独立 Session 绑给定 engine，失败只记日志。"""
    from sqlalchemy.orm import Session as SaSession

    async def run():
        with SaSession(bind=bind) as db:
            await compact_service.maybe_compact(db, session_id, redis_client, model_id=model_id)

    try:
        asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        logger.warning("后台压缩失败：%s", type(exc).__name__)
