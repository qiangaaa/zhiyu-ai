"""上下文 token 预算：防止输入 + 输出撑爆模型窗口（P2 定下的 65k 约束）。

关键认知：`max_tokens` 只是单次输出上限，调高它本身不会增加首字延迟；
真正拖慢 prefill 并撑爆窗口的是输入侧历史无限累积。因此提高输出上限
必须与输入侧预算裁剪配套——从最旧的历史轮次开始丢弃，保证
`输入估算 + max_tokens + 安全余量 <= 窗口`。
"""
import math

# 模型上下文窗口（P2 方案：服务器模型仅 65k tokens）。
CONTEXT_WINDOW_TOKENS = 65_536
# 预留给上游协议开销与估算误差的安全余量。
SAFETY_MARGIN_TOKENS = 2_048
# 视觉输入的保守 token 估计（压缩到最长边 1568px 后通常 1k–1.6k，留余量）。
IMAGE_INPUT_TOKEN_ESTIMATE = 2_048


def estimate_tokens(text: str | None) -> int:
    """保守估算文本 token 数：中文按 1.5 字符/token，其余按 4 字符/token。

    不引入 tiktoken 等离线依赖；宁可高估，让裁剪决策偏安全。
    """
    if not text:
        return 0
    chinese = 0
    wide_other = 0  # emoji / 假名 / CJK 扩展：通常 1 token/字符甚至更多
    for ch in text:
        code = ord(ch)
        if "\u4e00" <= ch <= "\u9fff":
            chinese += 1
        elif code >= 0x2E80 or 0x1F000 <= code <= 0x1FAFF:
            # CJK 扩展、假名、全角、emoji 等，通常 1 token/字甚至更多；
            # N2：按 1 字符/token 高估（原先按 2 低估 2~4 倍），保证裁剪偏安全。
            wide_other += 1
    ascii_etc = len(text) - chinese - wide_other
    return math.ceil(chinese / 1.5 + wide_other + ascii_etc / 4)


def estimate_message_content_tokens(content: object) -> int:
    """估算单条消息内容 token，兼容纯文本与 OpenAI 多模态 content list。"""
    if isinstance(content, str):
        return estimate_tokens(content)
    if not isinstance(content, list):
        return 0
    total = 0
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            total += estimate_tokens(str(part.get("text") or ""))
        elif part.get("type") in {"image_url", "input_image"}:
            total += IMAGE_INPUT_TOKEN_ESTIMATE
    return total


def estimate_messages_tokens(messages: list[dict]) -> int:
    """估算完整上游 messages 的输入 token，用于每次调用前的硬预算守卫。"""
    total = 0
    # 每条消息的角色/分隔协议也占少量开销，按固定 8 token 计。
    for message in messages:
        total += 8 + estimate_message_content_tokens(message.get("content"))
    return total


def fit_history_by_budget(
    history: list[dict],
    *,
    fixed_tokens: int,
    max_tokens: int,
    window: int = CONTEXT_WINDOW_TOKENS,
    margin: int = SAFETY_MARGIN_TOKENS,
) -> list[dict]:
    """从最近往前保留历史，直到输入预算用尽；返回按时间正序排列的条目。

    **入参 history 必须是时间正序（最旧在前）**：函数内部先 reversed()
    从最新往回保留，末尾再 reverse() 恢复正序。若误传 DESC（最新在前）
    会被反转两次，导致预算不足时保留最旧、丢弃最新，且顺序错乱（P0 事故）。
    每项需带 `tokens` 字段（用 estimate_tokens 预计算）。
    预算 = 窗口 - 余量 - 本次输出上限 - 固定部分(system/摘要/本轮输入)。
    预算 <= 0 时返回空列表——此时连历史都放不下，宁可丢历史也不能超窗。
    """
    budget = window - margin - max_tokens - fixed_tokens
    if budget <= 0:
        return []
    kept: list[dict] = []
    used = 0
    for item in reversed(history):
        cost = item.get("tokens", 0)
        if used + cost > budget:
            break
        used += cost
        kept.append(item)
    kept.reverse()
    return kept
