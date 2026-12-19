"""会话端点：开会话、历史记录、SSE 对话与消息查看。"""
from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import Assistant, Conversation, Message, MessageReference, User
from app.models.base import new_id
from app.schemas.assistant import ChatRequest, MessageOut, SessionCreate, SessionPatch
from app.services import attachment_service, chat_service, compact_service, conversation_service, sse
from app.services.audit_service import record as audit_record

router = APIRouter(tags=["session"])


def _client_ip(request: Request) -> str:
    """提取客户端 IP 用于审计。"""
    return client_ip(request)


def _get_assistant(db: Session, assistant_id: str, user: User) -> Assistant:
    """按 ID 取应用并校验归属。"""
    assistant = db.get(Assistant, assistant_id)
    if assistant is None or assistant.owner_id != user.id:
        raise BizError(404, "应用不存在")
    return assistant


def _get_session(db: Session, session_id: str, user: User) -> Conversation:
    """按 ID 取工作室会话并校验归属（F3：共用实现）。

    S2：通用会话（kind='general'）走 /general/*，这里一律 404；
    应用删除后 assistant_id 被置空但 kind 仍是 studio，历史照常可见。
    """
    return conversation_service.get_owned_session(
        db, session_id, user.id, conversation_service.KIND_STUDIO
    )


def _session_out(db: Session, conversation: Conversation) -> dict:
    """构造会话视图（F3：共用实现）。"""
    return conversation_service.session_out(db, conversation)


@router.post("/assistants/{assistant_id}/sessions")
def create_session(
    assistant_id: str,
    payload: SessionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """开启会话：仅 published 应用可开，先建记录拿 session_id。"""
    assistant = _get_assistant(db, assistant_id, user)
    if assistant.status != "published":
        raise BizError(403, "应用尚未发布，请先发布后再对话")
    conversation = Conversation(
        id=new_id(), user_id=user.id, assistant_id=assistant.id,
        title=(payload.title or "新会话").strip()[:100],
    )
    db.add(conversation)
    audit_record(
        db, actor=user, action="session.create", target_type="session",
        target_id=conversation.id, detail={"assistant_id": assistant.id}, ip=_client_ip(request),
    )
    db.commit()
    db.refresh(conversation)
    return ok(_session_out(db, conversation))


@router.get("/assistants/{assistant_id}/sessions")
def list_sessions(
    assistant_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """历史记录按钮：列出该应用下我的会话。"""
    _get_assistant(db, assistant_id, user)
    rows = db.execute(
        select(Conversation).where(
            Conversation.assistant_id == assistant_id,
            Conversation.user_id == user.id,
            Conversation.kind == conversation_service.KIND_STUDIO,
        ).order_by(Conversation.last_active_at.desc(), Conversation.id.asc())
    ).scalars().all()
    return ok([_session_out(db, row) for row in rows])


@router.get("/sessions/{session_id}")
def get_session(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """会话详情。"""
    return ok(_session_out(db, _get_session(db, session_id, user)))


@router.get("/sessions/{session_id}/messages")
def list_messages(
    session_id: str,
    before: str | None = Query(default=None, description="分页游标：早于此消息 ID"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """消息记录：含引用；is_compacted 的消息原文仍返回。"""
    _get_session(db, session_id, user)
    stmt = select(Message).where(Message.conversation_id == session_id)
    if before:
        cursor = db.get(Message, before)
        if cursor is not None:
            stmt = stmt.where(Message.created_at < cursor.created_at)
    rows = db.execute(
        stmt.order_by(Message.created_at.desc()).limit(limit)
    ).scalars().all()
    attachments_by_message = attachment_service.rows_by_messages(db, [m.id for m in rows])
    result = []
    for m in reversed(rows):
        refs = db.execute(
            select(MessageReference).where(MessageReference.message_id == m.id)
        ).scalars().all()
        data = MessageOut.model_validate(m).model_dump(mode="json")
        data["references"] = [
            {
                "id": r.id, "document_id": r.document_id, "chunk_id": r.chunk_id,
                "page_no": r.page_no, "snippet": r.snippet, "filename": r.filename,
            }
            for r in refs
        ]
        data["attachments"] = [
            attachment_service.serialize(item)
            for item in attachments_by_message.get(m.id, [])
        ]
        result.append(data)
    return ok(result)


@router.patch("/sessions/{session_id}")
def update_session(
    session_id: str,
    payload: SessionPatch,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """会话改名；工作室会话只支持 title，置顶/分组字段明确拒绝。

    SessionPatch 为通用对话扩展了 pinned/group_id；工作室端保持旧契约，
    收到这些字段返回 400 而不是静默忽略，避免调用方误以为已生效。
    """
    if payload.pinned is not None or "group_id" in payload.model_fields_set:
        raise BizError(400, "工作室会话仅支持修改标题")
    if payload.title is None:
        raise BizError(400, "缺少会话标题")
    conversation = _get_session(db, session_id, user)
    conversation.title = payload.title.strip()[:100]
    audit_record(
        db, actor=user, action="session.rename", target_type="session",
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
    """删除会话及其消息、引用与摘要（F3：清理共用实现）。"""
    conversation = _get_session(db, session_id, user)
    audit_record(
        db, actor=user, action="session.delete", target_type="session",
        target_id=session_id, ip=_client_ip(request),
    )
    cleanup_paths = conversation_service.delete_session(db, conversation)
    db.commit()
    attachment_service.cleanup_unused_paths(db, cleanup_paths)
    return ok(None)


@router.post("/sessions/{session_id}/chat")
async def chat(
    session_id: str,
    payload: ChatRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    redis_client=Depends(get_redis),
):
    """SSE 对话；回复落库后后台异步压缩。"""
    conversation = _get_session(db, session_id, user)
    assistant = db.get(Assistant, conversation.assistant_id) if conversation.assistant_id else None
    if assistant is None:
        raise BizError(404, "应用已删除，该会话不可继续对话")
    if assistant.status != "published":
        raise BizError(403, "应用已撤回为草稿，请先发布")
    if assistant.owner_id != user.id:
        raise BizError(404, "应用不存在")
    # S3：前置校验模型可用，让错误以 4xx JSON 返回而不是断流。
    chat_service.ensure_upstream_ready(db, assistant)
    attachments = attachment_service.load_for_chat(
        db, user.id, session_id, payload.attachment_ids
    )
    # O17：工作室对话同样在返回流前校验阅读范围，保证接口契约是 HTTP 400。
    attachment_service.validate_turn_request(
        db, attachments, payload.attachment_selection, payload.attachment_continue
    )

    # 首条消息自动生成标题；隔天恢复时补一次压缩。
    if conversation.title == "新会话":
        conversation.title = payload.content.strip()[:30]
        db.commit()
    idle_compact = compact_service.needs_idle_compact(conversation)

    async def generate():
        """生成 SSE 流；流结束后决定是否触发后台压缩。"""
        if idle_compact:
            import asyncio
            from sqlalchemy.orm import Session as SaSession

            # B2：空闲补压缩最多 10 秒，超时直接跳过，不阻塞首字。
            with SaSession(bind=db.get_bind()) as compact_db:
                try:
                    await asyncio.wait_for(
                        compact_service.maybe_compact(compact_db, session_id, redis_client), timeout=10
                    )
                except Exception as exc:  # noqa: BLE001
                    import logging

                    logging.getLogger("zhiyu.compact").warning(
                        "空闲补压缩跳过：%s", type(exc).__name__
                    )
        try:
            async for frame in chat_service.stream_reply(
                db, user, conversation, assistant, payload.content,
                enable_thinking=payload.enable_thinking,
                attachments=attachments,
                attachment_selection=payload.attachment_selection,
                attachment_continue=payload.attachment_continue,
            ):
                yield frame
        except BizError as exc:
            # S3：已发出响应头，只能以 SSE error 事件告知用户。
            yield sse.event("error", {"message": exc.message})
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger("zhiyu.chat").exception("对话流异常")
            yield sse.event("error", {"message": "服务异常，请稍后重试"})
        # 每轮结束触发异步压缩；传 engine 而非 Session，避免用已关闭的会话。
        background_tasks.add_task(_run_compact, session_id, db.get_bind(), redis_client)

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _run_compact(session_id: str, bind, redis_client) -> None:
    """后台压缩入口：用独立 Session 绑给定 engine，失败只记日志。"""
    import asyncio

    from sqlalchemy.orm import Session as SaSession

    async def run():
        with SaSession(bind=bind) as db:
            await compact_service.maybe_compact(db, session_id, redis_client)

    try:
        asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        import logging

        logging.getLogger("zhiyu.compact").warning("后台压缩失败：%s", type(exc).__name__)


@router.post("/assistants/{assistant_id}/preview")
async def preview(
    assistant_id: str,
    payload: ChatRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """编辑器调试预览：SSE 输出，不写库、不产生会话。"""
    assistant = _get_assistant(db, assistant_id, user)
    if payload.attachment_ids or payload.attachment_selection or payload.attachment_continue:
        raise BizError(400, "调试预览暂不支持附件，请在应用对话中上传")
    # S3：draft 也允许预览，但模型必须可用。
    chat_service.ensure_upstream_ready(db, assistant)

    # preview 用临时内存会话对象承载系统提示词与空摘要。
    from app.models import Conversation as Conv

    temp = Conv(
        id="preview", user_id=user.id, assistant_id=assistant.id,
        title="预览", summary=None,
    )

    async def generate():
        """生成预览流，不落库。"""
        try:
            async for frame in chat_service.stream_reply(
                db, user, temp, assistant, payload.content, preview=True,
                enable_thinking=payload.enable_thinking,
            ):
                yield frame
        except BizError as exc:
            # 与正式对话一致：流内业务异常显示具体原因，不笼统说"服务异常"。
            yield sse.event("error", {"message": exc.message})
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger("zhiyu.chat").exception("预览流异常")
            yield sse.event("error", {"message": "服务异常，请稍后重试"})

    return StreamingResponse(
        generate(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
