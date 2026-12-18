"""会话公共逻辑：按 kind 隔离取会话、输出序列化与删除清理。

F3：general.py 与 sessions.py 的会话查询/序列化/删除清理重复，
抽到这里共用。两端唯一差异是 kind（general/studio），由调用方传入。
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.responses import BizError
from app.models import Conversation, ConversationSummary, Message, MessageReference
from app.services import attachment_service
from app.schemas.assistant import SessionOut

KIND_GENERAL = "general"
KIND_STUDIO = "studio"


def get_owned_session(
    db: Session, session_id: str, user_id: str, kind: str
) -> Conversation:
    """按 ID 取会话并校验归属与类型；非本人或异类会话一律 404。

    kind 是关键：不能只看 assistant_id IS NULL——应用删除后工作室会话的
    assistant_id 也会被置空，只按 NULL 判断会误把历史暴露给通用对话（S2）。
    """
    conversation = db.get(Conversation, session_id)
    if (
        conversation is None
        or conversation.user_id != user_id
        or conversation.kind != kind
    ):
        raise BizError(404, "会话不存在")
    return conversation


def session_out(db: Session, conversation: Conversation) -> dict:
    """构造会话视图，附带消息数。"""
    count = db.execute(
        select(func.count(Message.id)).where(Message.conversation_id == conversation.id)
    ).scalar_one()
    data = SessionOut.model_validate(conversation).model_dump(mode="json")
    data["message_count"] = count
    return data


def delete_session(db: Session, conversation: Conversation) -> set[str]:
    """删除会话及其消息、引用与摘要（显式清理，不依赖方言级联）。

    调用方负责写审计与 commit；这里只做数据清理，并返回提交成功后待清理的
    候选附件文件路径（不能在 commit 前删文件）。
    引用表带 snippet 正文，必须先删，避免达梦不级联时残留。
    """
    session_id = conversation.id
    msg_ids = list(db.execute(
        select(Message.id).where(Message.conversation_id == session_id)
    ).scalars().all())
    if msg_ids:
        db.query(MessageReference).filter(
            MessageReference.message_id.in_(msg_ids)
        ).delete(synchronize_session=False)
    # 附件记录随会话清理；共享同一存储文件的续写副本仍在引用时保留磁盘文件。
    attachment_paths = attachment_service.delete_conversation_attachments(db, session_id)
    db.query(Message).filter_by(conversation_id=session_id).delete(synchronize_session=False)
    db.query(ConversationSummary).filter_by(conversation_id=session_id).delete(synchronize_session=False)
    db.delete(conversation)
    return attachment_paths
