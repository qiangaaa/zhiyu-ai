"""嵌入客户端：真实 OpenAI 兼容端点 + 离线确定性假向量。"""
import hashlib
import math
import time
from collections import OrderedDict

import httpx
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.ssrf import validate_internal_model_url


class EmbeddingError(Exception):
    pass


def _fake_embedding(text: str, dim: int) -> list[float]:
    """确定性伪向量：字符 n-gram 哈希后做 L2 归一化，仅供机制演示。"""
    vec = [0.0] * dim
    cleaned = "".join(text.lower().split())
    grams = [cleaned] if not cleaned else [
        cleaned[i:i + 2] for i in range(len(cleaned) - 1)
    ] or [cleaned]
    for gram in grams:
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        slot = int.from_bytes(digest, "little") % dim
        vec[slot] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


# R3 抖动治理：远程嵌入对同一 query 的多次调用可能有微小浮点差异
# （批大小/服务端精度），导致 top-k 边界并列翻转。缓存单条 query 向量，
# 既消除评测抖动，也省掉重复 API 调用。小 LRU + TTL，避免内存无限增长。
_QUERY_CACHE: OrderedDict[str, tuple[list[float], float]] = OrderedDict()
_QUERY_CACHE_MAX = 256
_QUERY_CACHE_TTL = 600  # 10 分钟


def clear_query_cache() -> None:
    """模型切换/配置变更时由外部调用清理（评测脚本每次运行也会清）。"""
    _QUERY_CACHE.clear()


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """批量生成向量；单条 query 走缓存，批量（文档入库）不走。"""
    dim = settings.embedding_dim
    if settings.embedding_fallback or not settings.embedding_base_url:
        # 假向量是纯 CPU 计算，4 万条会阻塞事件循环。
        return await run_in_threadpool(lambda: [_fake_embedding(t, dim) for t in texts])

    # 只缓存单条查询（对话/评测场景）；文档入库的批量请求不缓存（量大且唯一）。
    if len(texts) == 1:
        key = f"{settings.embedding_model_name}|{texts[0]}"
        hit = _QUERY_CACHE.get(key)
        if hit is not None and time.monotonic() - hit[1] <= _QUERY_CACHE_TTL:
            _QUERY_CACHE.move_to_end(key)
            return [list(hit[0])]
    else:
        key = None

    url = validate_internal_model_url(settings.embedding_base_url).rstrip("/")
    transport = httpx.AsyncHTTPTransport(retries=2)
    # 鉴权：内网模型通常不需要；百炼等公网端点必须带 Bearer。
    headers = (
        {"Authorization": f"Bearer {settings.embedding_api_key}"}
        if settings.embedding_api_key
        else {}
    )
    batch_size = max(1, settings.embed_batch)
    vectors: list[list[float]] = []
    try:
        async with httpx.AsyncClient(
            base_url=url, timeout=60, transport=transport, headers=headers
        ) as client:
            for start in range(0, len(texts), batch_size):
                batch = texts[start:start + batch_size]
                resp = await client.post(
                    "/embeddings",
                    json={"model": settings.embedding_model_name, "input": batch},
                )
                # 先按状态码给出可操作的提示，再交给 raise_for_status 处理其余错误。
                if resp.status_code in (401, 403):
                    raise EmbeddingError(
                        "嵌入服务鉴权失败：请检查 EMBEDDING_API_KEY 是否正确或已过期"
                    )
                if resp.status_code == 429:
                    raise EmbeddingError(
                        "嵌入服务限流（429）：请调小 EMBED_BATCH 或稍后重试"
                    )
                resp.raise_for_status()
                # 不假设返回顺序与请求一致：按 index 排序后再拼接。
                items = sorted(
                    resp.json().get("data", []),
                    key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
                )
                if len(items) != len(batch):
                    raise EmbeddingError("嵌入服务返回数量不匹配")
                vectors.extend(item["embedding"] for item in items)
    except EmbeddingError:
        raise  # 业务校验错误原样透出
    except httpx.HTTPError as exc:
        # 故障注入发现：网络超时/连接失败此前会裸抛，
        # 让上层误以为是文档损坏。统一包装成 EmbeddingError。
        raise EmbeddingError(f"嵌入服务不可用：{type(exc).__name__}") from exc
    for vec in vectors:
        if len(vec) != dim:
            # 维度由配置驱动；不匹配时明确告诉用户应该改哪个配置，
            # 而不是让他们猜（P1 最大的不确定性就是嵌入配置）。
            actual = len(vec)
            raise EmbeddingError(
                f"嵌入维度不匹配：期望 {dim}，实际 {actual}；"
                f"请在 .env 中设置 EMBEDDING_DIM={actual} 与模型实际维度一致"
            )
    if key is not None and vectors:
        _QUERY_CACHE[key] = (list(vectors[0]), time.monotonic())
        _QUERY_CACHE.move_to_end(key)
        while len(_QUERY_CACHE) > _QUERY_CACHE_MAX:
            _QUERY_CACHE.popitem(last=False)
    return vectors
