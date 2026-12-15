"""会话记忆压缩：结构化摘要 + 版本管理，防止 65k 上下文被撑爆。"""
import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.openai_compatible import complete
from app.core.config import settings
from app.core.context_budget import estimate_tokens
from app.core.model_params import (
    build_upstream_payload,
    general_chat_params_for_model,
    merge_studio_params,
)
from app.core.secrets import decrypt_secret
from app.models import Conversation, ConversationSummary, Message, Model, ModelProvider
from app.models.base import new_id

logger = logging.getLogger("zhiyu.compact")

# 摘要只保留最近 4 轮原文；待压缩消息不足 4 条不值得调模型。
KEEP_RECENT_TURNS = 4
MIN_COMPACT_MESSAGES = 4
IDLE_TRIGGER_MINUTES = 30
SUMMARY_TIMEOUT_SECONDS = 30
MAX_SUMMARY_CHARS = 2000

COMPACT_PROMPT = """请把以下对话压缩成结构化摘要，严格保留：
1. 用户明确表达的需求与偏好；
2. 已确认的事实与结论（含引用的文档或页码）；
3. 尚未解决的问题；
4. 用户身份相关信息（部门、工号等）。
不要逐字复述，不要新增原文中没有的信息。摘要不超过 2000 字。"""


def _provider_for(db: Session, assistant) -> tuple[str, str | None] | None:
    """取应用模型的上游地址与解密密钥；模型被删则返回 None。"""
    if not assistant or not assistant.model_id:
        return None
    model = db.get(Model, assistant.model_id)
    if model is None or not model.enabled:
        return None
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None or not provider.enabled:
        return None
    return provider.base_url, decrypt_secret(provider.api_key_encrypted)


async def maybe_compact(
    db: Session, session_id: str, redis_client=None, model_id: str | None = None
) -> bool:
    """执行一次增量压缩；失败只告警不抛，不阻塞对话主流程。

    B3：用 Redis SET NX EX 加锁，避免两轮并发压缩同一会话产生重复摘要。
    model_id 用于通用对话（无应用）指定压缩所用模型；工作室会话忽略它。
    返回是否真的生成了新摘要。
    """
    if redis_client is None:
        from app.core.cache import get_redis

        redis_client = get_redis()
    lock_key = f"compact:lock:{session_id}"
    try:
        acquired = redis_client.set(lock_key, "1", nx=True, ex=120)
    except Exception as exc:  # noqa: BLE001
        # Redis 不可用时退化为无锁：宁可偶发重复摘要，也不能丢记忆。
        logger.warning("压缩锁获取失败，降级为无锁：%s", type(exc).__name__)
        acquired = True
    if not acquired:
        logger.info("会话 %s 已有压缩任务在执行，跳过", session_id)
        return False

    try:
        return await _compact_unlocked(db, session_id, model_id)
    finally:
        try:
            redis_client.delete(lock_key)
        except Exception:  # noqa: BLE001
            pass


def _resolve_target(db: Session, assistant, model_id: str | None):
    """定位压缩用的模型、参数覆盖与上游；不可用时返回 (None, None, None)。

    工作室会话用应用绑定的模型；通用对话（assistant 为空）用请求里选的模型。
    """
    if assistant is not None:
        if not assistant.model_id:
            return None, None, None
        model = db.get(Model, assistant.model_id)
        override = assistant.config.get("model_params") if assistant.config else None
        return model, override, _provider_for(db, assistant)
    if not model_id:
        return None, None, None
    model = db.get(Model, model_id)
    if model is None or not model.enabled:
        return None, None, None
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None or not provider.enabled:
        return None, None, None
    return model, None, (provider.base_url, decrypt_secret(provider.api_key_encrypted))


async def _compact_unlocked(db: Session, session_id: str, model_id: str | None = None) -> bool:
    """实际压缩逻辑（调用方已持有锁）。"""
    conversation = db.get(Conversation, session_id)
    if conversation is None:
        return False

    messages = list(db.execute(
        select(Message).where(
            Message.conversation_id == session_id,
            Message.is_compacted.is_(False),
        ).order_by(Message.created_at)
    ).scalars().all())
    # D6：长消息场景下条数判据失效，未压缩历史估算 token ≥ 阈值也要触发。
    token_trigger = needs_compact_by_tokens(db, session_id, messages=messages)
    if len(messages) < MIN_COMPACT_MESSAGES + KEEP_RECENT_TURNS * 2 and not token_trigger:
        return False

    # 只压缩"最近 4 轮之前"的消息，避免把刚聊的内容也摘要掉。
    to_compact = messages[: -(KEEP_RECENT_TURNS * 2)] if len(messages) > KEEP_RECENT_TURNS * 2 else []
    if not to_compact:
        return False
    if len(to_compact) < MIN_COMPACT_MESSAGES and not token_trigger:
        return False

    from app.models import Assistant

    assistant = db.get(Assistant, conversation.assistant_id) if conversation.assistant_id else None
    model, override, upstream = _resolve_target(db, assistant, model_id)
    if upstream is None or model is None:
        logger.warning("会话 %s 的模型不可用，跳过压缩", session_id)
        return False
    base_url, api_key = upstream

    history = "\n".join(
        f"{'用户' if m.role == 'user' else '助手'}: {m.content[:1000]}" for m in to_compact
    )
    if assistant is not None:
        # F2-08：复用会话实际生效的参数，而非固定通用参数。
        # Kimi K3.1 Pro 等模型只接受 temperature=1 / top_p=0.95，
        # 用 general_chat_params() 必然 400，导致记忆压缩静默失效。
        params, _source = merge_studio_params(model.params, override)
    else:
        # R1：通用对话实际参数已改为「模型默认层 + 通用兜底」，
        # 压缩必须用同一套参数，否则参数敏感模型（Kimi）压缩仍会 400 静默失败。
        params = general_chat_params_for_model(model)
    payload = build_upstream_payload(
        model.model_name,
        [
            {"role": "system", "content": COMPACT_PROMPT},
            {"role": "user", "content": history},
        ],
        params,
        stream=False,
    )
    payload["max_tokens"] = 1024

    try:
        summary, usage = await asyncio.wait_for(
            complete(base_url, api_key, payload), timeout=SUMMARY_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        logger.warning("会话 %s 压缩超时（%ss）", session_id, SUMMARY_TIMEOUT_SECONDS)
        return False
    except Exception as exc:  # noqa: BLE001 压缩是增强，失败不影响对话
        # 记录异常消息（截断去敏）便于定位参数不合规等可修复问题。
        logger.warning(
            "会话 %s 压缩失败：%s: %s", session_id, type(exc).__name__, str(exc)[:200]
        )
        return False

    summary = summary.strip()[:MAX_SUMMARY_CHARS]
    if not summary:
        return False

    covered_up_to = to_compact[-1].id
    db.add(ConversationSummary(
        id=new_id(), conversation_id=session_id, summary=summary,
        covered_up_to=covered_up_to, token_usage=usage,
    ))
    conversation.summary = summary
    conversation.summary_up_to = covered_up_to
    conversation.summary_version += 1
    for message in to_compact:
        message.is_compacted = True
    db.commit()
    logger.info("会话 %s 压缩完成，版本 %s", session_id, conversation.summary_version)
    return True


def needs_compact_by_tokens(
    db: Session, session_id: str, messages: list[Message] | None = None
) -> bool:
    """未压缩历史的估算 token 达到阈值就触发（D6，长消息场景的治本判据）。"""
    if messages is None:
        messages = list(db.execute(
            select(Message).where(
                Message.conversation_id == session_id,
                Message.is_compacted.is_(False),
            )
        ).scalars().all())
    total = sum(estimate_tokens(m.content or "") for m in messages)
    return total >= settings.general_compact_token_threshold


def needs_idle_compact(conversation: Conversation) -> bool:
    """判断是否因长时间未活动需要补压缩。"""
    if conversation.last_active_at is None:
        return False
    now = datetime.now(UTC).replace(tzinfo=None)
    return now - conversation.last_active_at > timedelta(minutes=IDLE_TRIGGER_MINUTES)
