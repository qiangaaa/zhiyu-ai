"""通用对话端点：无应用、无知识库的 SSE 对话（P3 W3）。

与工作室会话严格隔离——所有查询强制 kind='general'（S2），
拿工作室 session_id 调本模块一律 404，防止串话。

会话工作区（置顶/分组/批量/续写）同样只作用于当前用户的 general 会话；
所有新端点先校验归属与 kind，审计只记 ID/动作，不落消息正文。
"""
import asyncio
import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import ChatAttachment, Conversation, ConversationGroup, Message, MessageReference, User
from app.models.base import new_id
from app.schemas.assistant import (
    ConversationGroupCreate,
    ConversationGroupOut,
    MessageOut,
    SessionBatchRequest,
    SessionCreate,
    SessionPatch,
)
from app.schemas.general import GeneralChatRequest
from app.services import attachment_service, chat_service, compact_service, conversation_service, sse
from app.services.audit_service import record as audit_record

router = APIRouter(prefix="/general", tags=["general"])

logger = logging.getLogger("zhiyu.general")

# 空闲补压缩最多等待 10 秒，超时直接跳过，不阻塞首字。
IDLE_COMPACT_TIMEOUT = 10

# 续写（fork）标题后缀与统一 100 字标题上限。
FORK_TITLE_SUFFIX = "（续）"
MAX_TITLE_LENGTH = 100

# 批量动作与审计动作一一对应，避免散落的魔法字符串。
BATCH_AUDIT_ACTIONS = {
    "delete": "general.session.batch_delete",
    "move": "general.session.batch_move",
    "pin": "general.session.batch_pin",
    "unpin": "general.session.batch_unpin",
}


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


def _now_utc_naive() -> datetime:
    """返回与库内一致的 UTC-naive 当前时间（置顶与 fork 共用）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _get_owned_group(db: Session, group_id: str, user: User) -> ConversationGroup:
    """按 ID 取分组并校验归属；不存在或属于他人一律 404，不暴露他人分组。"""
    group = db.get(ConversationGroup, group_id)
    if group is None or group.user_id != user.id:
        raise BizError(404, "分组不存在")
    return group


def _fork_title(source_title: str) -> str:
    """生成续写标题「原标题（续）」；标题超过 100 字时截断原标题保留后缀。"""
    base = (source_title or "").strip() or "新对话"
    keep = MAX_TITLE_LENGTH - len(FORK_TITLE_SUFFIX)
    return f"{base[:keep]}{FORK_TITLE_SUFFIX}"


def _session_order() -> tuple:
    """通用会话列表排序：置顶在前（pinned_at 倒序），其余按最近活跃倒序。

    用 CASE 表达式表达「pinned_at IS NULL」，避免依赖各数据库对布尔值
    排序的差异（SQLite/PG/达梦对 NULL 与布尔排序行为不同）。
    """
    pinned_rank = case((Conversation.pinned_at.is_(None), 1), else_=0)
    # 同一批置顶共用一个 now；秒级/数据库精度下需追求可复现，末尾追加主键。
    return (
        pinned_rank, Conversation.pinned_at.desc(),
        Conversation.last_active_at.desc(), Conversation.id.asc(),
    )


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
    """我的通用会话列表：置顶在前（pinned_at 倒序），其余按最近活跃倒序。"""
    rows = db.execute(
        select(Conversation).where(
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        ).order_by(*_session_order())
    ).scalars().all()
    return ok([_session_out(db, row) for row in rows])


@router.get("/groups")
def list_groups(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """当前用户的分组列表（含 session_count），按 sort_order、创建时间升序。"""
    session_count = (
        select(func.count(Conversation.id))
        .where(
            Conversation.group_id == ConversationGroup.id,
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        )
        .correlate(ConversationGroup)
        .scalar_subquery()
    )
    rows = db.execute(
        select(ConversationGroup, session_count.label("session_count"))
        .where(ConversationGroup.user_id == user.id)
        .order_by(
            ConversationGroup.sort_order.asc(), ConversationGroup.created_at.asc(),
            ConversationGroup.id.asc(),
        )
    ).all()
    result = []
    for group, count in rows:
        data = ConversationGroupOut.model_validate(group).model_dump(mode="json")
        # session_count 不在 ORM 列上，由聚合子查询回填。
        data["session_count"] = int(count or 0)
        result.append(data)
    return ok(result)


@router.post("/groups")
def create_group(
    payload: ConversationGroupCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """创建当前用户的分组；同用户重名返回 409，审计 general.group.create。"""
    name = payload.name
    duplicate = db.execute(
        select(ConversationGroup.id).where(
            ConversationGroup.user_id == user.id,
            ConversationGroup.name == name,
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise BizError(409, "分组名称已存在")
    group = ConversationGroup(id=new_id(), user_id=user.id, name=name)
    db.add(group)
    audit_record(
        db, actor=user, action="general.group.create", target_type="conversation_group",
        target_id=group.id, detail={"name": name}, ip=_client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        # 并发创建同名分组时由 (user_id, name) 唯一约束兜底。
        db.rollback()
        raise BizError(409, "分组名称已存在") from exc
    db.refresh(group)
    return ok(ConversationGroupOut.model_validate(group).model_dump(mode="json"))


@router.patch("/groups/{group_id}")
def update_group(
    group_id: str,
    payload: ConversationGroupCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """重命名当前用户的分组；同用户重名 409，审计 general.group.update。"""
    group = _get_owned_group(db, group_id, user)
    name = payload.name
    if group.name != name:
        duplicate = db.execute(
            select(ConversationGroup.id).where(
                ConversationGroup.user_id == user.id,
                ConversationGroup.name == name,
                ConversationGroup.id != group.id,
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise BizError(409, "分组名称已存在")
        group.name = name
        audit_record(
            db, actor=user, action="general.group.update", target_type="conversation_group",
            target_id=group.id, detail={"name": name}, ip=_client_ip(request),
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise BizError(409, "分组名称已存在") from exc
        db.refresh(group)
    count = db.execute(
        select(func.count(Conversation.id)).where(
            Conversation.group_id == group.id,
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        )
    ).scalar_one()
    data = ConversationGroupOut.model_validate(group).model_dump(mode="json")
    data["session_count"] = int(count or 0)
    return ok(data)


@router.delete("/groups/{group_id}")
def delete_group(
    group_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """删除当前用户的分组，并把其中的通用会话移回未分组；写入删除审计。"""
    group = _get_owned_group(db, group_id, user)
    moved = db.execute(
        update(Conversation)
        .where(
            Conversation.group_id == group.id,
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        )
        .values(group_id=None)
    ).rowcount or 0
    audit_record(
        db, actor=user, action="general.group.delete", target_type="conversation_group",
        target_id=group.id, detail={"moved_sessions": int(moved)}, ip=_client_ip(request),
    )
    db.delete(group)
    db.commit()
    return ok({"moved_sessions": int(moved)}, "分组已删除，会话已移到未分组")


@router.post("/sessions/batch")
def batch_sessions(
    payload: SessionBatchRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """批量删除/移动/置顶/取消置顶通用会话。

    先整体校验全部会话均为当前用户的 general 会话（任一不满足则整批 404，
    不做部分执行），再在同一事务内执行并写一条批量审计。返回实际发生变更的
    id 列表与数量（置顶/移动幂等，无变化时 affected=0 且不写审计）。
    """
    action = payload.action
    if action == "move" and "group_id" not in payload.model_fields_set:
        raise BizError(400, "移动分组需要指定 group_id（移到未分组请传 null）")

    # 去重并保留请求顺序，避免重复 ID 造成重复计数与审计。
    ids = list(dict.fromkeys(payload.ids))
    rows = db.execute(
        select(Conversation).where(
            Conversation.id.in_(ids),
            Conversation.user_id == user.id,
            Conversation.kind == "general",
        )
    ).scalars().all()
    by_id = {row.id: row for row in rows}
    if len(by_id) != len(ids):
        raise BizError(404, "会话不存在或无权操作")
    ordered = [by_id[session_id] for session_id in ids]
    audit_action = BATCH_AUDIT_ACTIONS[action]

    if action == "delete":
        cleanup_paths: set[str] = set()
        for conversation in ordered:
            cleanup_paths |= conversation_service.delete_session(db, conversation)
        audit_record(
            db, actor=user, action=audit_action, target_type="session",
            detail={"ids": ids}, ip=_client_ip(request),
        )
        db.commit()
        attachment_service.cleanup_unused_paths(db, cleanup_paths)
        return ok({
            "action": action, "deleted": len(ids), "affected": len(ids), "ids": ids,
        })

    if action == "move":
        group_id = payload.group_id
        if group_id is not None:
            _get_owned_group(db, group_id, user)
        changed = [row for row in ordered if row.group_id != group_id]
        for conversation in changed:
            conversation.group_id = group_id
        affected_ids = [conversation.id for conversation in changed]
        detail = {"ids": affected_ids, "group_id": group_id}
    elif action == "pin":
        now = _now_utc_naive()
        changed = [row for row in ordered if row.pinned_at is None]
        for conversation in changed:
            conversation.pinned_at = now
        affected_ids = [conversation.id for conversation in changed]
        detail = {"ids": affected_ids}
    else:  # unpin
        changed = [row for row in ordered if row.pinned_at is not None]
        for conversation in changed:
            conversation.pinned_at = None
        affected_ids = [conversation.id for conversation in changed]
        detail = {"ids": affected_ids}

    if changed:
        audit_record(
            db, actor=user, action=audit_action, target_type="session",
            detail=detail, ip=_client_ip(request),
        )
        db.commit()
    return ok({
        "action": action, "updated": len(changed), "affected": len(changed),
        "ids": affected_ids,
    })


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
    attachments_by_message = attachment_service.rows_by_messages(db, [m.id for m in rows])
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
        data["attachments"] = [
            attachment_service.serialize(item)
            for item in attachments_by_message.get(message.id, [])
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
    """修改通用会话：title / pinned / group_id 任意组合，按实际变更写审计。"""
    conversation = _get_general_session(db, session_id, user)
    fields = payload.model_fields_set
    # 先校验分组归属，避免非法分组下先写出其它审计或内存改动。
    if "group_id" in fields and payload.group_id is not None:
        _get_owned_group(db, payload.group_id, user)

    changed = False
    if "title" in fields and payload.title is not None:
        title = payload.title.strip()
        if conversation.title != title:
            conversation.title = title
            audit_record(
                db, actor=user, action="general.session.rename", target_type="session",
                target_id=session_id, detail={"title": title}, ip=_client_ip(request),
            )
            changed = True

    if "pinned" in fields and payload.pinned is not None:
        if payload.pinned and conversation.pinned_at is None:
            conversation.pinned_at = _now_utc_naive()
            audit_record(
                db, actor=user, action="general.session.pin", target_type="session",
                target_id=session_id, ip=_client_ip(request),
            )
            changed = True
        elif not payload.pinned and conversation.pinned_at is not None:
            conversation.pinned_at = None
            audit_record(
                db, actor=user, action="general.session.unpin", target_type="session",
                target_id=session_id, ip=_client_ip(request),
            )
            changed = True

    if "group_id" in fields and conversation.group_id != payload.group_id:
        conversation.group_id = payload.group_id
        audit_record(
            db, actor=user, action="general.session.move_group", target_type="session",
            target_id=session_id, detail={"group_id": payload.group_id},
            ip=_client_ip(request),
        )
        changed = True

    if changed:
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
    cleanup_paths = conversation_service.delete_session(db, conversation)
    db.commit()
    attachment_service.cleanup_unused_paths(db, cleanup_paths)
    return ok(None)


@router.post("/sessions/{session_id}/fork")
def fork_session(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """在新对话中继续：复制当前会话全部消息与引用到新会话，原会话不变。

    新会话沿用原标题（加“（续）”、超 100 字截断）、原 assistant_id 与分组，
    不置顶；summary 清空且 summary_version=0；空会话返回 400。仅允许
    fork 当前用户自己的 general 会话。
    """
    source = _get_general_session(db, session_id, user)
    messages = db.execute(
        select(Message)
        .where(Message.conversation_id == source.id)
        .order_by(Message.created_at.asc(), Message.id.asc())
    ).scalars().all()
    if not messages:
        raise BizError(400, "当前会话还没有消息")

    # 一次查询取回全部引用，按“消息顺序 + 引用原顺序”分组，避免大 IN 查询。
    refs = db.execute(
        select(MessageReference)
        .join(Message, MessageReference.message_id == Message.id)
        .where(Message.conversation_id == source.id)
        .order_by(
            Message.created_at.asc(),
            Message.id.asc(),
            MessageReference.created_at.asc(),
            MessageReference.id.asc(),
        )
    ).scalars().all()
    refs_by_message: dict[str, list[MessageReference]] = {}
    for ref in refs:
        refs_by_message.setdefault(ref.message_id, []).append(ref)

    now = _now_utc_naive()
    new_conversation = Conversation(
        id=new_id(),
        user_id=user.id,
        assistant_id=source.assistant_id,
        kind=conversation_service.KIND_GENERAL,
        title=_fork_title(source.title),
        summary=None,
        summary_up_to=None,
        summary_version=0,
        group_id=source.group_id,
        pinned_at=None,
        last_active_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(new_conversation)
    db.flush()

    # 复制时间戳按原顺序重排为互不相同的秒级时间：避免同一秒内排序不稳定
    # （达梦/秒级精度下按 ID 排序会打乱消息与引用顺序），且均不晚于当前时间。
    cursor = now - timedelta(seconds=len(messages) + len(refs) + 1)
    attachments_by_message = attachment_service.rows_by_messages(db, [m.id for m in messages])
    for message in messages:
        cursor += timedelta(seconds=1)
        copied_message = Message(
            id=new_id(),
            conversation_id=new_conversation.id,
            role=message.role,
            content=message.content,
            reasoning_content=message.reasoning_content,
            token_usage=message.token_usage,
            is_debug=message.is_debug,
            # fork 不复制旧摘要，因此旧消息必须重新参与可压缩历史；否则既无摘要
            # 又因 is_compacted=True 被 compact 永久跳过，续写会话会丢历史。
            is_compacted=False,
            params_snapshot=message.params_snapshot,
            tool_calls=message.tool_calls,
            created_at=cursor,
        )
        db.add(copied_message)
        attachment_id_map: dict[str, str] = {}
        # 续写复制附件元数据行并共享同一存储文件；未关联旧消息或旧会话时保留独立行。
        for source_attachment in attachments_by_message.get(message.id, []):
            copied_attachment_id = new_id()
            db.add(ChatAttachment(
                id=copied_attachment_id, user_id=user.id, conversation_id=new_conversation.id,
                message_id=copied_message.id, filename=source_attachment.filename,
                mime_type=source_attachment.mime_type, kind=source_attachment.kind,
                size=source_attachment.size, sort_order=source_attachment.sort_order,
                storage_path=source_attachment.storage_path,
                extracted_text=source_attachment.extracted_text,
                summary=source_attachment.summary,
                chunk_count=source_attachment.chunk_count,
                model_storage_path=source_attachment.model_storage_path,
            ))
            attachment_service.clone_attachment_chunks(
                db, source_attachment.id, copied_attachment_id
            )
            attachment_id_map[source_attachment.id] = copied_attachment_id
        copied_message.attachment_context = attachment_service.remap_attachment_context(
            message.attachment_context, attachment_id_map
        )
        for ref in refs_by_message.get(message.id, []):
            cursor += timedelta(seconds=1)
            db.add(MessageReference(
                id=new_id(),
                message_id=copied_message.id,
                document_id=ref.document_id,
                chunk_id=ref.chunk_id,
                page_no=ref.page_no,
                snippet=ref.snippet,
                filename=ref.filename,
                score=ref.score,
                created_at=cursor,
            ))

    audit_record(
        db, actor=user, action="general.session.fork", target_type="session",
        target_id=new_conversation.id,
        detail={"source_id": source.id, "message_count": len(messages)},
        ip=_client_ip(request),
    )
    db.commit()
    return ok(_session_out(db, new_conversation))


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
    attachments = attachment_service.load_for_chat(
        db, user.id, session_id, payload.attachment_ids
    )
    # O17：在返回 StreamingResponse 前完成阅读范围校验；非法请求应直接 HTTP 400。
    attachment_service.validate_turn_request(
        db, attachments, payload.attachment_selection, payload.attachment_continue
    )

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
                db, conversation, model, payload.content, payload.enable_thinking,
                attachments=attachments,
                attachment_selection=payload.attachment_selection,
                attachment_continue=payload.attachment_continue,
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
