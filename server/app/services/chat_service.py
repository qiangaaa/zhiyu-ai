"""对话编排：检索 → 上下文拼装 → 参数合并 → 上游流式 → 落库。"""
import asyncio
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import AsyncIterator
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.base import UpstreamError
from app.adapters.openai_compatible import complete, stream_chat
from app.core.config import settings
from app.core.context_budget import (
    CONTEXT_WINDOW_TOKENS,
    IMAGE_INPUT_TOKEN_ESTIMATE,
    SAFETY_MARGIN_TOKENS,
    estimate_messages_tokens,
    estimate_tokens,
    fit_history_by_budget,
)
from app.core.model_params import (
    THINKING_MIN_MAX_TOKENS,
    build_upstream_payload,
    general_chat_params_for_model,
    merge_studio_params,
    supports_thinking,
)
from app.core.responses import BizError
from app.core.secrets import decrypt_secret
from app.models import (
    Assistant,
    AssistantKbBinding,
    ChatAttachment,
    Conversation,
    Document,
    Message,
    MessageReference,
    Model,
    ModelProvider,
    User,
)
from app.models.base import new_id
from app.services import attachment_service, general_knowledge_service, query_rewrite, retrieval_service, sse
from app.services.compact_service import KEEP_RECENT_TURNS

logger = logging.getLogger("zhiyu.chat")

FULL_READ_SYSTEM_PROMPT = """你在逐批通读用户上传的文档，并维护一份滚动摘要。
请把已有摘要与新片段合并成一份不超过 1200 字的结构化摘要，保留：文档主题、关键事实、数字、日期、条款编号、条目列表、章节/片段出处。
不要编造片段中没有的信息；如果新片段与前文有冲突，请保留冲突并标注。只输出更新后的摘要。"""

ATTACHMENT_PRIORITY_SYSTEM_PROMPT = """本轮用户上传了附件，附件内容在用户消息的【用户上传的附件】部分提供。
回答本轮问题时必须优先依据用户上传的附件；单位内部知识片段只能作为补充，不能覆盖附件中的明确内容。
即使内部资料没有提到某个关键词，也必须先检查附件片段，不得仅因内部资料未覆盖就声称附件没有相关内容。
如果内部资料与附件不一致，以用户本轮上传的附件为准，并说明依据来自上传附件。"""


def _attachment_context_budget(
    messages: list[dict], user_input: str, attachments: list[ChatAttachment] | None,
    max_tokens: int,
) -> int:
    """在 system/摘要之后计算本轮附件可分到的 token 预算（至少为历史留少量余量）。"""
    base_tokens = sum(estimate_tokens(str(message.get("content") or "")) for message in messages)
    current_tokens = estimate_tokens(user_input)
    image_tokens = sum(
        IMAGE_INPUT_TOKEN_ESTIMATE for row in (attachments or []) if row.kind == "image"
    )
    input_limit = CONTEXT_WINDOW_TOKENS - SAFETY_MARGIN_TOKENS - max_tokens
    available = input_limit - base_tokens - current_tokens - image_tokens
    # 给历史至少留约 1k token 的呼吸空间；附件上下文硬上限 12k token。
    return max(0, min(attachment_service.ATTACHMENT_CONTEXT_BUDGET_TOKENS, available - 1024))


def _enforce_input_budget(messages: list[dict], params) -> None:
    """调用上游前硬守卫：输入 + 输出 + 安全余量绝不能超过上下文窗口。"""
    input_tokens = estimate_messages_tokens(messages)
    allowed_output = CONTEXT_WINDOW_TOKENS - SAFETY_MARGIN_TOKENS - input_tokens
    if allowed_output < 64:
        raise BizError(400, "当前对话上下文仍然过长，请压缩历史或减少本次附件内容后重试")
    if params.max_tokens > allowed_output:
        params.max_tokens = allowed_output
        logger.info("上下文硬预算生效：本次输出上限收紧为 %s token", allowed_output)


async def _rolling_full_read_summary(
    db: Session, model: Model, *, base_url: str, api_key: str | None, params,
    attachments: list[ChatAttachment], query: str,
) -> str | None:
    """对长文档分批顺序通读、逐次合并滚动摘要；任何一步失败则回退检索模式。"""
    try:
        return await _rolling_full_read_summary_inner(
            db, model, base_url=base_url, api_key=api_key, params=params,
            attachments=attachments, query=query,
        )
    except Exception as exc:  # noqa: BLE001 - 通读准备任何步骤失败都回退检索
        # X4：DB 类异常会让事务进入 failed 状态，仅返回 None 后续查询仍会失败。
        try:
            db.rollback()
        except Exception:  # noqa: BLE001 保底清理失败只记录，继续回退检索
            logger.warning("通读失败后回滚事务异常", exc_info=True)
        logger.warning("附件分轮通读准备失败，回退片段检索：%s", type(exc).__name__)
        return None


def _safe_full_read_usage(
    db: Session, attachments: list[ChatAttachment], conversation_id: str,
) -> dict:
    """X4：通读 usage 是展示元数据，DB 异常时回滚并降级空 usage，不打断回答。"""
    try:
        return attachment_service.full_read_usage(db, attachments, conversation_id)
    except Exception as exc:  # noqa: BLE001 usage 元数据失败不能影响主流程
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            logger.warning("通读 usage 失败后回滚异常", exc_info=True)
        logger.warning("通读 usage 生成失败，降级为空：%s", type(exc).__name__)
        return {}


async def _rolling_full_read_summary_inner(
    db: Session, model: Model, *, base_url: str, api_key: str | None, params,
    attachments: list[ChatAttachment], query: str,
) -> str | None:
    """实际滚动摘要流程；外层统一捕获 DB 查询/payload 构造等准备异常。"""
    batches = attachment_service.full_read_batches(db, attachments)
    if len(batches) <= 1:
        return None
    files = [row.filename for row in attachments if row.kind == "file"]
    summary = ""
    for index, batch in enumerate(batches, start=1):
        local_params = params.model_copy(deep=True)
        local_params.enable_thinking = False
        local_params.max_tokens = 1280
        previous = summary or "（尚无摘要）"
        prompt = (
            f"用户的问题：{query}\n"
            f"这是第 {index}/{len(batches)} 批文档片段。\n"
            f"已有滚动摘要：\n{previous}\n\n新片段：\n{batch}"
        )
        payload = build_upstream_payload(
            model.model_name,
            [
                {"role": "system", "content": FULL_READ_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            local_params, stream=False, thinking_capable=False,
        )
        try:
            updated, _usage = await asyncio.wait_for(
                complete(base_url, api_key, payload), timeout=60,
            )
        except Exception as exc:  # noqa: BLE001 - 通读失败降级为片段检索
            logger.warning("附件分轮通读失败（%s/%s）：%s", index, len(batches), type(exc).__name__)
            return None
        updated = (updated or "").strip()
        if not updated:
            logger.warning("附件分轮通读返回空摘要（%s/%s），回退片段检索", index, len(batches))
            return None
        summary = updated[:4000]
    if not summary:
        return None
    # 单文件时把滚动摘要写回附件，后续历史上下文直接用简短摘要。
    if len(files) == 1:
        target = next(row for row in attachments if row.kind == "file")
        attachment_service.update_file_summary(db, target.id, summary)
    header = (
        f"【通读摘要】以下内容来自对附件（{'、'.join(files)}）按顺序分 {len(batches)} 批滚动通读，"
        f"完整原文未全量注入：\n"
    )
    return header + summary


def _friendly_image_error(message: str) -> str:
    """把图片相关上游错误包装成用户可读提示，同时保留上游原文便于定位。"""
    text = (message or "").strip()
    lower = text.lower()
    hints = ("image", "vision", "multimodal", "content type", "invalid", "400", "422", "图片", "图像", "模态")
    if any(hint in lower for hint in hints):
        return (
            "当前模型未能接收图片输入（可能不支持图片）。请切换支持图片的模型后重试；"
            f"原问题和附件已保留。上游提示：{text[:240]}"
        )
    return text

# 输出被上游按 max_tokens 截断时追加的提示；若回答停在未闭合的代码围栏里，
# 先补一个围栏结束符，保证提示不会被渲染进代码块。
TRUNCATION_NOTICE = "（本次回答已达到输出长度上限，内容可能不完整；请让模型分段继续输出。）"
_FENCE_LINE_RE = re.compile(r"(?m)^\s*```")


def _truncation_notice(content: str) -> str:
    """生成长回答被截断的可见提示；未闭合代码块时先自动闭合围栏。"""
    notice = f"\n\n{TRUNCATION_NOTICE}"
    if len(_FENCE_LINE_RE.findall(content)) % 2 == 1:
        notice = f"\n```{notice}"
    return notice

# 通用对话始终注入的身份与约束：声明为「翊鸣大模型」，并禁止对内部事实编造数据。
GENERAL_LANGUAGE_SYSTEM_PROMPT = (
    "你是「翊鸣大模型」，本单位部署的离线智能助手。默认使用简体中文回答；"
    "除必要的专有名词、代码、文件名、命令、缩写，或用户明确要求其他语言外，"
    "不要使用英文单词或整句英文。"
    "涉及本单位内部事实（制度、政策、组织、人员、经营与统计数据等）时，"
    "只能依据本轮提供的内部资料片段或用户上传的附件回答；"
    "没有提供资料或资料未覆盖时，必须明确说明「内部资料未覆盖」，"
    "不得用通用知识、估算、推测或编造数字来回答。"
    "用户询问你的身份时，回答你是翊鸣大模型。"
)


def ensure_upstream_ready(db: Session, assistant: Assistant) -> None:
    """前置校验：模型与供应商可用；在返回 StreamingResponse 之前调用。

    否则异常会在 generator 首个 yield 前抛出，响应头已发出，
    前端只能看到断流而收不到 error 事件。
    """
    if not assistant.model_id:
        raise BizError(400, "应用未绑定模型，请先在编辑器中配置模型")
    model = db.get(Model, assistant.model_id)
    if model is None or not model.enabled:
        raise BizError(400, "应用绑定的模型已停用，请联系管理员")
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None or not provider.enabled:
        raise BizError(400, "模型供应商已停用，请联系管理员")


def _upstream(db: Session, assistant: Assistant) -> tuple[str, str | None, Model]:
    """取应用模型的上游地址、密钥与模型记录。

    端点已通过 ensure_upstream_ready 前置校验，这里只做零查询的防御式断言：
    不重复查库，但把"调用方已校验"这个不变量写成代码，避免 P3 新增调用方
    （分享页、定时摘要、批处理）忘记校验时出现 AttributeError 报 500。
    """
    model = db.get(Model, assistant.model_id) if assistant.model_id else None
    if model is None:
        raise BizError(400, "应用未绑定模型或模型已被删除，请先在编辑器中重新选择")
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None:
        raise BizError(400, "模型供应商不可用，请联系管理员")
    return provider.base_url, decrypt_secret(provider.api_key_encrypted), model


def _bound_kb_ids(db: Session, assistant_id: str) -> list[str]:
    """列出应用绑定的知识库。"""
    return list(db.execute(
        select(AssistantKbBinding.kb_id).where(
            AssistantKbBinding.assistant_id == assistant_id
        )
    ).scalars().all())


def _recent_user_queries(db: Session, conversation_id: str, limit: int = 1) -> list[str]:
    """取本会话最近几条**用户**提问，按由近到远返回。

    调用发生在写本轮用户消息之前，所以最近一条就是「上一轮」。只用于多轮
    指代补全（D2），不参与上下文拼装（那边有预算裁剪的独立逻辑）。
    """
    rows = db.execute(
        select(Message.content).where(
            Message.conversation_id == conversation_id,
            Message.role == "user",
        ).order_by(Message.created_at.desc()).limit(limit)
    ).scalars().all()
    return [content for content in rows if content]


def _rank_context_refs(refs: list[dict]) -> list[dict]:
    """多库合并时先按证据类型分组：exact 优先于 RRF/余弦，组内按分数降序。

    不同知识库可能一个返回 exact(0.9~0.99)、另一个返回 RRF(数十)；直接比较
    score 会让 exact 被挤出上下文。sort 稳定，同组同分保持检索库顺序。
    """
    return sorted(
        refs,
        key=lambda ref: (0 if ref.get("score_kind") == "exact" else 1, -float(ref.get("score") or 0)),
    )


async def _retrieve_context(
    db: Session, user: User, assistant: Assistant, query: str,
    history_queries: list[str] | None = None,
) -> tuple[list[dict], dict[str, str]]:
    """按绑定知识库检索；返回引用列表与 document_id→filename 映射。"""
    all_refs: list[dict] = []
    filenames: dict[str, str] = {}
    intent_text = (
        query_rewrite.rewrite(query, history_queries).text
        if settings.retrieval_rewrite_enabled else query
    )
    legal_reference_query = query_rewrite.is_legal_reference_query(intent_text)
    for kb_id in _bound_kb_ids(db, assistant.id):
        hits = await retrieval_service.search_kb(
            db, user, kb_id, query, top_k=4, history_queries=history_queries
        )
        # S3 阈值拒答：没有任何向量证据达到阈值时，不给模型任何片段，
        # 避免它在无依据时硬答（refs=[] 会走"知识库无相关内容"分支）。
        if retrieval_service.should_abstain(hits, exact_exempt=legal_reference_query):
            logger.info("会话检索拒答：kb=%s query=%s", kb_id, query[:40])
            continue
        refs = retrieval_service.hits_to_refs(hits)
        for ref in refs:
            doc = db.get(Document, ref["document_id"])
            if doc:
                filenames[ref["document_id"]] = doc.filename
                ref["filename"] = doc.filename
        all_refs.extend(refs)
    # 先按证据类型分组（exact 优先），避免 RRF 高分数把精确条文挤出上下文。
    top_refs = _rank_context_refs(all_refs)[:4]
    # B4：hits_to_refs 每库都从 1 开始编号，合并后统一重排，
    # 否则 system prompt 的 [1] 与界面引用 chip 对不上。
    for index, ref in enumerate(top_refs, start=1):
        ref["index"] = index
    return top_refs, filenames


def _build_messages(
    db: Session,
    assistant: Assistant,
    conversation: Conversation,
    user_input: str,
    refs: list[dict],
    max_tokens: int = 2048,
    attachments: list[ChatAttachment] | None = None,
    attachment_context_override: str | None = None,
    attachment_selection: dict[str, list[int]] | None = None,
    attachment_continue: list[str] | None = None,
    attachment_usage_out: dict | None = None,
) -> list[dict]:
    """拼装上游 messages：系统提示词 + 摘要 + 预算内的最近历史 + 本轮输入。

    max_tokens 参与输入预算计算：输出上限越高，留给历史的输入预算越小，
    从而保证「输入 + 输出 + 余量 <= 65k 窗口」，提高输出上限不会撑爆上下文。
    """
    # D1：用完整切片注入（hits_to_refs 已按句末截到 1200 字），
    # 不再用 content[:300] 的 UI 短摘要——那会把 300–600 字的结构化切片腰斩。
    retrieved = "\n\n".join(
        f"[{r['index']}] {r.get('content') or r['snippet']}"
        + (f"（第 {r['page_no']} 页）" if r.get("page_no") else "")
        for r in refs
    ) if refs else "（知识库无足够依据：请直接说明知识库中没有相关内容，不要编造答案，建议用户补充文档或换个问法）"

    # P3 S1：注入给模型的"当前时间"用展示时区，不能用 UTC，
    # 否则本地上午 9 点会被说成凌晨 1 点。
    now = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d %H:%M")
    system = retrieval_service.render_system_prompt(
        assistant.system_prompt, user_input, retrieved, now
    )
    if not refs:
        system += "\n注意：知识库未检索到相关内容，请明确说明，不要编造政策或事实。"

    messages: list[dict] = [{"role": "system", "content": system}]
    if conversation.summary:
        messages.append({
            "role": "system",
            "content": f"以下是此前对话的摘要，请据此保持上下文连贯：\n{conversation.summary}",
        })
    if attachments:
        messages.append({"role": "system", "content": ATTACHMENT_PRIORITY_SYSTEM_PROMPT})

    history = list(db.execute(
        select(Message).where(
            Message.conversation_id == conversation.id
        ).order_by(Message.created_at.desc()).limit(KEEP_RECENT_TURNS * 2)
    ).scalars().all())
    # 输入预算：固定部分（system + 摘要 + 本轮输入）先占位，剩余额度的历史从近到远保留。
    # 输出上限越高，历史预算越小，保证「输入 + 输出 + 余量 <= 65k 窗口」。
    attachment_rows = attachment_service.rows_by_messages(
        db, [message_id for m in history if (message_id := getattr(m, "id", None))]
    )
    # 本轮附件只按预算放入：小文档全量，大文档按问题检索分片；通读任务用滚动摘要覆盖。
    attachment_budget = _attachment_context_budget(messages, user_input, attachments, max_tokens)
    attachment_usage: dict = {}
    if attachment_context_override is not None:
        attachment_context = attachment_context_override
        attachment_usage = _safe_full_read_usage(db, attachments or [], conversation.id)
    elif attachments:
        context_result = attachment_service.build_current_context_result(
            db, user_input, attachments, attachment_budget,
            selections=attachment_selection, continue_ids=attachment_continue,
            conversation_id=conversation.id,
        )
        attachment_context = context_result.text
        attachment_usage = context_result.as_dict()
    else:
        attachment_context = ""
    if attachment_usage_out is not None:
        attachment_usage_out.clear()
        attachment_usage_out.update(attachment_usage)
    current_text = attachment_service.compose_prompt_text(user_input, attachment_context)
    image_tokens = sum(
        IMAGE_INPUT_TOKEN_ESTIMATE for row in (attachments or []) if row.kind == "image"
    )
    fixed_tokens = sum(estimate_tokens(m["content"]) for m in messages) + estimate_tokens(current_text) + image_tokens
    # P0：DB 查询是 created_at DESC（最新在前），而 fit_history_by_budget 要求
    # 入参为时间正序（它内部 reversed 从最新往回保留、最后 reverse 回正序）。
    # 直接喂 DESC 会被反转两次 → 顺序错乱且预算不足时留最旧丢最新。
    history_items: list[dict] = []
    for message in reversed(history):
        content = attachment_service.history_text(
            message.content, attachment_rows.get(getattr(message, "id", None), [])
        ) if message.role == "user" else message.content
        history_items.append({
            "role": message.role, "content": content, "tokens": estimate_tokens(content),
        })
    kept = fit_history_by_budget(history_items, fixed_tokens=fixed_tokens, max_tokens=max_tokens)
    if len(kept) < len(history_items):
        # LT-02：裁剪是静默的，至少留一条可观测日志，便于排查「模型忘了前文」。
        logger.info(
            "会话 %s 上下文预算裁剪：丢弃 %s/%s 条历史（max_tokens=%s）",
            conversation.id, len(history_items) - len(kept), len(history_items), max_tokens,
        )
    for item in kept:
        messages.append({"role": item["role"], "content": item["content"]})
    # 图片附件不预判模型能力，统一以 image_url 图片块发给上游，是否接受由上游决定。
    messages.append({
        "role": "user",
        "content": attachment_service.compose_user_content(user_input, attachments or [], attachment_context),
    })
    return messages


@dataclass
class _StreamState:
    """一次流式对话的可变状态，供转发与落库阶段共享。"""

    collected: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    usage: dict | None = None
    error: str | None = None
    finish_reason: str | None = None


async def _forward_stream(
    base_url: str,
    api_key: str | None,
    payload: dict,
    state: _StreamState,
    show_reasoning: bool = True,
) -> AsyncIterator[str]:
    """转发上游事件为 SSE 帧，同时把内容累积到 state；不负责落库。"""
    try:
        async for item in stream_chat(base_url, api_key, payload):
            if item["type"] == "delta":
                state.collected.append(item["content"])
                yield sse.event("delta", {"content": item["content"]})
            elif item["type"] == "reasoning":
                state.reasoning.append(item["content"])
                if show_reasoning:
                    yield sse.event("reasoning", {"content": item["content"]})
            elif item["type"] == "usage":
                state.usage = item["usage"]
            elif item["type"] == "finish":
                state.finish_reason = item.get("reason")
    except asyncio.CancelledError:
        state.error = "对话已中断"
        raise
    except UpstreamError as exc:
        # F2-07：参数不合规等 4xx 保留上游具体原因，便于用户与运维定位。
        logger.warning("对话上游返回错误（%s）：%s", exc.status_code, exc)
        state.error = str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("对话上游调用失败：%s", type(exc).__name__)
        state.error = "模型服务暂时不可用，请稍后重试"


def _persist_user_message(
    db: Session,
    conversation: Conversation,
    content: str,
    attachments: list[ChatAttachment] | None = None,
    attachment_context: dict | None = None,
) -> None:
    """先落用户消息：失败或中断时用户仍能看到自己问过什么。

    F3-02 重试去重：若会话最后一条消息就是同内容的 user 消息（说明上一轮
    失败后尚未产生 assistant 回复），重试直接复用它，不再新增一条，
    避免历史与 compact 摘要里同一问题出现两次。
    """
    now = datetime.now(UTC).replace(tzinfo=None)
    last = db.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    reuse_last = last is not None and last.role == "user" and last.content == content
    if reuse_last:
        # S17/X1：同内容还必须是同一组文件；历史附件复用会克隆出新记录 ID，
        # 所以比较稳定的 storage_path 多重集合，而不是易变记录 ID。
        requested_files = Counter(item.storage_path for item in (attachments or []))
        existing_files = Counter(db.execute(
            select(ChatAttachment.storage_path).where(ChatAttachment.message_id == last.id)
        ).scalars().all())
        reuse_last = requested_files == existing_files
    if reuse_last:
        # 复用上一条失败的用户消息，附件在下方重新绑定到同一条消息。
        message = last
    else:
        message = Message(
            id=new_id(), conversation_id=conversation.id, role="user", content=content,
            attachment_context=attachment_context,
            created_at=now,  # 真实时间，不用 -1s 偏移（C1）
        )
        db.add(message)
        db.flush()
    message.attachment_context = attachment_context
    binding_map: dict[str, str] = {}
    if attachments:
        # 流式响应开始时依赖注入的 Session 可能已结束事务，之前加载的 ORM 对象会脱离会话；
        # 因此按 ID 在当前事务中重新查询附件，再绑定到刚保存的用户消息。
        attachment_ids = list(dict.fromkeys(item.id for item in attachments))
        refreshed = db.execute(
            select(ChatAttachment).where(ChatAttachment.id.in_(attachment_ids))
        ).scalars().all()
        by_id = {row.id: row for row in refreshed}
        ordered = [by_id[attachment_id] for attachment_id in attachment_ids if attachment_id in by_id]
        if reuse_last:
            # X1：重试复用 last 时，其附件已经是克隆后的记录；按稳定 storage_path
            # 映射回 last 上现有记录，不能再克隆一份挂到同一消息（否则重复附件行）。
            existing_rows = list(db.execute(
                select(ChatAttachment)
                .where(ChatAttachment.message_id == message.id)
                .order_by(ChatAttachment.sort_order.asc(), ChatAttachment.id.asc())
            ).scalars().all())
            ids_by_path: dict[str, list[str]] = {}
            existing_by_id = {row.id: row for row in existing_rows}
            for existing in existing_rows:
                ids_by_path.setdefault(existing.storage_path, []).append(existing.id)
            for sort_order, requested in enumerate(ordered):
                candidates = ids_by_path.get(requested.storage_path)
                if candidates:
                    existing_id = candidates.pop(0)
                    binding_map[requested.id] = existing_id
                    # 复审建议：复用旧消息时也按本次请求顺序刷新已有克隆记录的 sort_order。
                    existing_by_id[existing_id].sort_order = sort_order
        else:
            # 首次发送把待发送附件绑定到消息；重试复用的已绑定附件会复制共享存储的绑定记录。
            binding_map = attachment_service.bind_to_message(db, ordered, message.id, conversation.id)
    if attachment_context:
        # 复用旧附件时 bind_to_message 会克隆新附件 ID，使用记录同步换键，
        # 否则页面的阅读进度会按旧 ID 找不到当前消息的附件。
        message.attachment_context = attachment_service.remap_attachment_context(
            attachment_context, binding_map
        )
    else:
        message.attachment_context = None
    conversation.last_active_at = now
    db.commit()


async def _run_stream(
    db: Session,
    conversation: Conversation,
    *,
    base_url: str,
    api_key: str | None,
    payload: dict,
    refs: list[dict],
    params,
    user_content: str,
    preview: bool = False,
    route_name: str | None = None,
    public_snippet: bool = True,
    show_reasoning: bool = True,
    attachments: list[ChatAttachment] | None = None,
    attachment_context: dict | None = None,
) -> AsyncIterator[str]:
    """流式对话的共享内核：落用户消息 → 发引用 → 转发 → 落助手消息。

    工作室对话与通用对话共用这段逻辑（P3 W3），差异只在
    上游地址、请求体与引用列表，均由调用方准备好。
    """
    # 必须在发 reference 之前提交：客户端收到引用即断开时不能丢用户消息。
    if not preview:
        _persist_user_message(
            db, conversation, user_content, attachments=attachments,
            attachment_context=attachment_context,
        )

    if attachment_context and attachment_context.get("total"):
        # 先告诉前端本轮选中了哪些片段、还有哪些未读；历史消息也保存了同一份记录。
        yield sse.event("attachment_usage", attachment_context)

    if route_name:
        # 通用对话的可选事件：前端可用它显示「本次参考了 XX 分类」。
        yield sse.event("route", {"category": route_name})

    for ref in refs:
        # D1：refs 里的 content 是给 prompt 用的完整切片，不随 SSE 下发
        # （前端只用 snippet 显示引用 chip，避免响应体积翻倍）。
        public_ref = {k: v for k, v in ref.items() if k != "content"}
        # 通用对话不授权查看原文：snippet 也不下发（历史接口同样剥空）。
        if not public_snippet:
            public_ref["snippet"] = ""
        yield sse.event("reference", public_ref)

    state = _StreamState()
    assistant_msg_id: str | None = None
    fallback_text = ""
    truncated_text = ""
    try:
        async for frame in _forward_stream(
            base_url, api_key, payload, state, show_reasoning=show_reasoning,
        ):
            yield frame
    finally:
        # S2：无论正常结束、上游异常还是被取消，非空回答都落库。
        # GeneratorExit/CancelledError 下不能 yield，只做同步落库。
        if not state.collected and state.reasoning and not state.error:
            # 思考过程吃完了输出预算，模型没有产出最终回答。不能静默空白：
            # 落一条明确的兜底说明，并随 done 一起返回。
            if state.finish_reason == "length":
                fallback_text = (
                    "思考过程较长，已用完本次输出上限，未生成最终回答。"
                    "请重试，或关闭深度思考后再试。"
                )
            else:
                fallback_text = "模型只输出了思考过程，没有生成最终回答，请重试。"
            state.collected.append(fallback_text)
        elif state.finish_reason == "length" and state.collected and not state.error:
            # 已有正文但上游按 max_tokens 停止：内容本身未被后端截断，但可能
            # 停在半句/半个代码块。统一追加可见提示，流式与历史都保留说明。
            truncated_text = _truncation_notice("".join(state.collected))
            state.collected.append(truncated_text)
        if not preview and state.collected:
            try:
                assistant_msg_id = _persist_assistant(
                    db, conversation, "".join(state.collected),
                    state.reasoning if show_reasoning else [],
                    state.usage, refs, params
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("助手消息落库失败：%s", type(exc).__name__)

    if state.error and attachments and any(row.kind == "image" for row in attachments):
        state.error = _friendly_image_error(state.error)
    if not state.error and not preview and state.collected and attachments:
        # 首次图片回答成功后保存简短文字摘要，后续历史轮只带摘要、不重传图片。
        try:
            attachment_service.record_reply_summary(
                db, [row.id for row in attachments], "".join(state.collected)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("附件摘要保存失败：%s", type(exc).__name__)
    if state.error:
        yield sse.event("error", {"message": state.error})
        return
    if fallback_text:
        yield sse.event("delta", {"content": fallback_text})
    if truncated_text:
        yield sse.event("delta", {"content": truncated_text})
    if preview:
        yield sse.event("done", {"message_id": None, "token_usage": state.usage, "preview": True})
        return
    yield sse.event("done", {"message_id": assistant_msg_id, "token_usage": state.usage})


async def stream_reply(
    db: Session,
    user: User,
    conversation: Conversation,
    assistant: Assistant,
    content: str,
    preview: bool = False,
    enable_thinking: bool | None = None,
    attachments: list[ChatAttachment] | None = None,
    attachment_selection: dict[str, list[int]] | None = None,
    attachment_continue: list[str] | None = None,
) -> AsyncIterator[str]:
    """逐条产出 SSE 事件字符串；preview 模式不写库。

    只做编排：取上游 → 检索 → 拼上下文 → 参数合并 → 交给共享内核。
    各阶段细节在辅助函数中，便于单测与维护（F2-03）。
    """
    base_url, api_key, model = _upstream(db, assistant)
    # D2：多轮指代补全需要上一轮提问；此时本轮用户消息尚未落库，取到的就是上一轮。
    recent_queries = _recent_user_queries(db, conversation.id)
    refs, filenames = await _retrieve_context(
        db, user, assistant, content, history_queries=recent_queries
    )
    for ref in refs:
        if not ref.get("filename"):
            ref["filename"] = filenames.get(ref["document_id"], "未知文档")

    # 先合并参数：max_tokens 决定输入侧历史预算，必须在拼上下文之前拿到。
    params, _source = merge_studio_params(
        model.params, assistant.config.get("model_params") if assistant.config else None
    )
    # 工作室对话/预览可由请求显式覆盖深度思考开关；不传时沿用应用配置与模型默认。
    if enable_thinking is not None:
        if enable_thinking and not supports_thinking(model.params, model.model_name):
            raise BizError(400, "当前模型不支持深度思考")
        params.enable_thinking = enable_thinking
    if params.enable_thinking:
        params.max_tokens = max(params.max_tokens, THINKING_MIN_MAX_TOKENS)
    attachment_context_override: str | None = None
    if (attachments and not attachment_selection and not attachment_continue
            and attachment_service.wants_full_read(content)):
        attachment_context_override = await _rolling_full_read_summary(
            db, model, base_url=base_url, api_key=api_key, params=params,
            attachments=attachments, query=content,
        )
    attachment_usage: dict = {}
    # 必须在写用户消息之前拼上下文，否则历史里会多出本轮用户消息。
    messages = _build_messages(
        db, assistant, conversation, content, refs, max_tokens=params.max_tokens,
        attachments=attachments, attachment_context_override=attachment_context_override,
        attachment_selection=attachment_selection, attachment_continue=attachment_continue,
        attachment_usage_out=attachment_usage,
    )
    _enforce_input_budget(messages, params)
    payload = build_upstream_payload(
        model.model_name, messages, params, stream=True,
        thinking_capable=supports_thinking(model.params, model.model_name),
    )

    async for frame in _run_stream(
        db, conversation,
        base_url=base_url, api_key=api_key, payload=payload,
        refs=refs, params=params, user_content=content, preview=preview,
        show_reasoning=params.enable_thinking,
        attachments=attachments, attachment_context=attachment_usage,
    ):
        yield frame


def resolve_general_model(db: Session, model_id: str) -> Model:
    """校验通用对话所选模型：必须是已启用、供应商可用的 LLM。

    可见性沿用 /models?capability=LLM：用户列表里能看到的模型都能切换。
    """
    model = db.get(Model, model_id)
    if model is None:
        raise BizError(400, "模型不存在，请刷新模型列表后重试")
    if model.capability != "LLM":
        raise BizError(400, "只能选择对话模型")
    if not model.enabled:
        raise BizError(400, "该模型已停用，请换一个")
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None or not provider.enabled:
        raise BizError(400, "模型供应商已停用，请联系管理员")
    return model


def ensure_thinking_supported(model: Model, enable_thinking: bool | None) -> None:
    """深度思考开关前置校验：不支持就明确报错，不静默忽略（D2a）。"""
    if enable_thinking and not supports_thinking(model.params, model.model_name):
        raise BizError(400, "当前模型不支持深度思考")


def _build_general_messages(
    db: Session, conversation: Conversation, user_input: str, max_tokens: int = 2048,
    knowledge_system: str | None = None,
    attachments: list[ChatAttachment] | None = None,
    attachment_context_override: str | None = None,
    attachment_selection: dict[str, list[int]] | None = None,
    attachment_continue: list[str] | None = None,
    attachment_usage_out: dict | None = None,
) -> list[dict]:
    """通用对话上下文：内部知识 system + 摘要 + 预算内历史 + 本轮输入。

    小项 3：通用会话原先只取最近 4 轮，长消息下仍可能撑爆 65k 窗口
    （max_tokens 已提到 32768）。改为与工作室同口径的 token 预算裁剪。
    W3：内部知识 system 计入 fixed_tokens，片段挤历史时由预算函数裁剪。
    """
    messages: list[dict] = []
    if knowledge_system:
        messages.append({"role": "system", "content": knowledge_system})
    messages.append({"role": "system", "content": GENERAL_LANGUAGE_SYSTEM_PROMPT})
    if conversation.summary:
        messages.append({
            "role": "system",
            "content": f"以下是此前对话的摘要，请据此保持上下文连贯：\n{conversation.summary}",
        })
    if attachments:
        messages.append({"role": "system", "content": ATTACHMENT_PRIORITY_SYSTEM_PROMPT})
    history = list(db.execute(
        select(Message).where(
            Message.conversation_id == conversation.id
        ).order_by(Message.created_at.desc()).limit(KEEP_RECENT_TURNS * 2)
    ).scalars().all())
    attachment_rows = attachment_service.rows_by_messages(
        db, [message_id for m in history if (message_id := getattr(m, "id", None))]
    )
    # DB 是 DESC，转时间正序后再进预算函数（同 P0 修法）。
    history_items: list[dict] = []
    for message in reversed(history):
        content = attachment_service.history_text(
            message.content, attachment_rows.get(getattr(message, "id", None), [])
        ) if message.role == "user" else message.content
        history_items.append({
            "role": message.role, "content": content, "tokens": estimate_tokens(content),
        })
    attachment_budget = _attachment_context_budget(messages, user_input, attachments, max_tokens)
    attachment_usage: dict = {}
    if attachment_context_override is not None:
        attachment_context = attachment_context_override
        attachment_usage = _safe_full_read_usage(db, attachments or [], conversation.id)
    elif attachments:
        context_result = attachment_service.build_current_context_result(
            db, user_input, attachments, attachment_budget,
            selections=attachment_selection, continue_ids=attachment_continue,
            conversation_id=conversation.id,
        )
        attachment_context = context_result.text
        attachment_usage = context_result.as_dict()
    else:
        attachment_context = ""
    if attachment_usage_out is not None:
        attachment_usage_out.clear()
        attachment_usage_out.update(attachment_usage)
    current_text = attachment_service.compose_prompt_text(user_input, attachment_context)
    image_tokens = sum(
        IMAGE_INPUT_TOKEN_ESTIMATE for row in (attachments or []) if row.kind == "image"
    )
    fixed_tokens = sum(estimate_tokens(m["content"]) for m in messages) + estimate_tokens(current_text) + image_tokens
    kept = fit_history_by_budget(history_items, fixed_tokens=fixed_tokens, max_tokens=max_tokens)
    if len(kept) < len(history_items):
        logger.info(
            "通用会话 %s 上下文预算裁剪：丢弃 %s/%s 条历史（max_tokens=%s）",
            conversation.id, len(history_items) - len(kept), len(history_items), max_tokens,
        )
    for item in kept:
        messages.append({"role": item["role"], "content": item["content"]})
    messages.append({
        "role": "user",
        "content": attachment_service.compose_user_content(user_input, attachments or [], attachment_context),
    })
    return messages


async def stream_reply_general(
    db: Session,
    conversation: Conversation,
    model: Model,
    content: str,
    enable_thinking: bool = False,
    attachments: list[ChatAttachment] | None = None,
    attachment_selection: dict[str, list[int]] | None = None,
    attachment_continue: list[str] | None = None,
) -> AsyncIterator[str]:
    """通用对话：规则/向量路由到管理员维护的单位知识，参数固定。

    模型可用性与深度思考能力已由调用方前置校验；路由或检索异常一律降级为
    不注入知识，不影响主回答。
    """
    provider = db.get(ModelProvider, model.provider_id)
    if provider is None:
        raise BizError(400, "模型供应商不可用，请联系管理员")
    # R1：读模型默认参数层，避免 Kimi 这类只接受固定参数（如 temperature=1）
    # 的模型 100% 上游 400；用户开关只覆盖 enable_thinking。
    params = general_chat_params_for_model(model)
    params.enable_thinking = bool(enable_thinking)
    if params.enable_thinking:
        params.max_tokens = max(params.max_tokens, THINKING_MIN_MAX_TOKENS)
    attachment_context_override: str | None = None
    if (attachments and not attachment_selection and not attachment_continue
            and attachment_service.wants_full_read(content)):
        attachment_context_override = await _rolling_full_read_summary(
            db, model, base_url=provider.base_url,
            api_key=decrypt_secret(provider.api_key_encrypted), params=params,
            attachments=attachments, query=content,
        )
    attachment_usage: dict = {}

    # W3：路由与检索失败不能影响回答，统一吞掉异常按 miss 处理。
    try:
        # 与个人工坊一致，把上一轮用户提问交给路由/检索做多轮指代补全。
        recent_queries = _recent_user_queries(db, conversation.id)
        route_result = await general_knowledge_service.route(
            db, content, history_queries=recent_queries,
        )
        hits = await general_knowledge_service.retrieve(db, route_result)
    except Exception:  # noqa: BLE001
        logger.warning("通用知识路由异常，按未命中处理", exc_info=True)
        route_result = general_knowledge_service.RouteResult(None, [], "miss")
        hits = []

    refs: list[dict] = []
    knowledge_system: str | None = None
    if hits:
        now = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d %H:%M:%S")
        # 从检索片段（必要时取命中知识库的首批片段）识别所服务的单位名称，写入身份提示。
        unit_name = general_knowledge_service.resolve_unit_name(
            db, hits, route_result.category.kb_id if route_result.category else None,
        )
        knowledge_system, prompt_hits = general_knowledge_service.build_system_prompt_and_hits(
            hits, now, unit_name=unit_name,
        )
        # S3：引用列表与 prompt 使用同一批已过滤/截断的 hits，避免编号错位或下发未入 prompt 的引用。
        refs = retrieval_service.hits_to_refs(prompt_hits)
        for index, ref in enumerate(refs, start=1):
            ref["index"] = index
            doc = db.get(Document, ref["document_id"])
            ref["filename"] = doc.filename if doc else "未知文档"
    else:
        stale_warning = general_knowledge_service.stale_kb_warning(db, route_result)
        if stale_warning:
            knowledge_system = (
                "【内部知识库提示】" + stale_warning +
                " 如果用户问题与上传附件有关，仍应优先依据附件回答。"
            )

    # 先拿参数再拼上下文：max_tokens 决定输入侧历史预算（小项 3）。
    messages = _build_general_messages(
        db, conversation, content, max_tokens=params.max_tokens,
        knowledge_system=knowledge_system, attachments=attachments,
        attachment_context_override=attachment_context_override,
        attachment_selection=attachment_selection, attachment_continue=attachment_continue,
        attachment_usage_out=attachment_usage,
    )
    _enforce_input_budget(messages, params)
    payload = build_upstream_payload(
        model.model_name, messages, params, stream=True,
        thinking_capable=supports_thinking(model.params, model.model_name),
    )

    async for frame in _run_stream(
        db, conversation,
        base_url=provider.base_url,
        api_key=decrypt_secret(provider.api_key_encrypted),
        payload=payload,
        refs=refs,
        params=params,
        user_content=content,
        route_name=route_result.category.name if route_result.category else None,
        public_snippet=False,  # 用户看不到内部资料原文
        show_reasoning=enable_thinking,
        attachments=attachments, attachment_context=attachment_usage,
    ):
        yield frame


def _persist_assistant(
    db: Session,
    conversation: Conversation,
    final_text: str,
    reasoning_parts: list[str],
    usage: dict | None,
    refs: list[dict],
    params,
) -> str:
    """只写助手消息与引用，更新活跃时间；返回消息 ID。"""
    now_dt = datetime.now(UTC).replace(tzinfo=None)
    assistant_msg = Message(
        id=new_id(), conversation_id=conversation.id, role="assistant", content=final_text,
        reasoning_content="".join(reasoning_parts) or None,
        token_usage=usage, params_snapshot=params.model_dump(),
        created_at=now_dt,
    )
    db.add(assistant_msg)
    db.flush()
    for ref in refs:
        db.add(MessageReference(
            id=new_id(), message_id=assistant_msg.id,
            document_id=ref.get("document_id"), chunk_id=ref.get("chunk_id"),
            page_no=ref.get("page_no"), snippet=ref["snippet"],
            filename=ref.get("filename", "未知文档"),
            score=ref.get("score"),  # S2：留存命中得分，便于回溯引用依据
        ))
    conversation.last_active_at = now_dt
    db.commit()
    return assistant_msg.id
