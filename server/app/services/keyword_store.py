"""关键词检索：进程内 BM25 索引（S1 混合检索）。

与 BlobVectorStore 同思路：按 KB 缓存、LRU + TTL，不新建表
（避免达梦 FTS 方言问题）。文档写入时由 document_service 调用 invalidate。

领域词典：app-data/jieba_userdict.txt（可选），一行一词，管理员可加
「售后规范」「A 类工单」等领域词；启动时加载一次。
"""
import math
import re
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, select

from app.models.document import Document
from sqlalchemy.orm import Session

from app.models.document import DocumentChunk
from app.services.vector_store import SearchHit

try:
    import jieba

    # C 盘写入管控：jieba 默认把词典缓存写到系统 TEMP（本机是 C:\...\Temp\jieba.cache）。
    # 第一次 load_userdict/lcut 前把 tmp_dir 改到项目 app-data 下（D 盘）。
    _cache_dir = Path(__file__).resolve().parents[2] / "app-data" / "jieba-cache"
    _cache_dir.mkdir(parents=True, exist_ok=True)
    jieba.dt.tmp_dir = str(_cache_dir)
except ImportError:  # 依赖缺失时降级为字符级切分，不让服务起不来。
    jieba = None  # type: ignore[assignment]


# K3：常见中文虚词/高频无区分度词，不进 BM25 索引。
STOP_WORDS = frozenset("""
的 了 和 是 在 我 有 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好 自己 这
"""
.split())
# K4：编号规范化——字母数字交界插空格 + 分隔符统一为空格。
# 让 SKU2024-017 与 SKU-2024-017 都切成 ['sku','2024','017']（复测返工）。
_BOUNDARY_RE = re.compile(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])")
_SEPARATOR_RE = re.compile(r"[-_/]")

_DICT_LOADED = False


def _ensure_userdict() -> None:
    """加载领域词典（只加载一次）。"""
    global _DICT_LOADED
    if _DICT_LOADED or jieba is None:
        return
    _DICT_LOADED = True
    path = Path(__file__).resolve().parents[2] / "app-data" / "jieba_userdict.txt"
    if path.is_file():
        try:
            jieba.load_userdict(str(path))
        except Exception:  # noqa: BLE001 词典损坏不应阻断检索
            pass


def tokenize(text: str) -> list[str]:
    """中文分词：编号规范化 + jieba 搜索模式 + 停用词过滤（K3/K4）。"""
    _ensure_userdict()
    # K4 返工：先把 -_/ 统一成空格，再在字母数字交界插空格，
    # 使 SKU2024-017 与 SKU-2024-017 切词完全等价（去掉连字符 token）。
    normalized = _SEPARATOR_RE.sub(" ", text)
    normalized = _BOUNDARY_RE.sub(" ", normalized)
    if jieba is not None:
        raw = jieba.lcut_for_search(normalized)
    else:
        # 无 jieba：英文/数字按连续串，中文按单字。
        raw, buf = [], ""
        for ch in normalized:
            if ch.isalnum():
                buf += ch
            else:
                if buf:
                    raw.append(buf)
                    buf = ""
                if not ch.isspace():
                    raw.append(ch)
        if buf:
            raw.append(buf)
    return [
        t for t in (item.strip().lower() for item in raw)
        if t and t not in STOP_WORDS and not t.isspace()
    ]


@dataclass
class _Bm25Entry:
    chunk_ids: list[str]
    document_ids: list[str]
    contents: list[str]
    page_nos: list[int | None]
    doc_freqs: list[Counter] = field(default_factory=list)
    df: Counter = field(default_factory=Counter)
    avgdl: float = 0.0
    loaded_at: float = 0.0
    version: tuple = ()


class KeywordStore:
    """进程内 BM25 索引，按 KB 缓存。"""

    MAX_KB = 8
    TTL_SECONDS = 300
    K1 = 1.2
    B = 0.75

    def __init__(self) -> None:
        self._cache: OrderedDict[str, _Bm25Entry] = OrderedDict()

    def invalidate(self, kb_id: str) -> None:
        self._cache.pop(kb_id, None)

    def _load(self, db: Session, kb_id: str) -> _Bm25Entry | None:
        row = db.execute(
            select(func.count(Document.id), func.max(Document.updated_at))
            .where(Document.kb_id == kb_id)
        ).one()
        version = (int(row[0] or 0), row[1])
        entry = self._cache.get(kb_id)
        if entry is not None:
            if time.monotonic() - entry.loaded_at <= self.TTL_SECONDS and entry.version == version:
                self._cache.move_to_end(kb_id)
                return entry
            self._cache.pop(kb_id, None)
        rows = db.execute(
            select(DocumentChunk).where(DocumentChunk.kb_id == kb_id).order_by(DocumentChunk.chunk_index)
        ).scalars().all()
        if not rows:
            return None
        doc_freqs: list[Counter] = []
        df: Counter = Counter()
        total_len = 0
        for row in rows:
            toks = tokenize(row.content)
            tf = Counter(toks)
            doc_freqs.append(tf)
            total_len += len(toks)
            for term in tf:
                df[term] += 1
        # K3：出现在超过一半切片的词没有区分度（如大库里的「P3」「测试」），丢弃。
        high_freq = {term for term, count in df.items() if count > len(rows) / 2}
        for tf in doc_freqs:
            for term in high_freq:
                tf.pop(term, None)
        for term in high_freq:
            df.pop(term, None)
        entry = _Bm25Entry(
            chunk_ids=[r.id for r in rows],
            document_ids=[r.document_id for r in rows],
            contents=[r.content for r in rows],
            page_nos=[r.page_no for r in rows],
            doc_freqs=doc_freqs,
            df=df,
            avgdl=total_len / len(rows) if rows else 0.0,
            loaded_at=time.monotonic(),
            version=version,
        )
        self._cache[kb_id] = entry
        self._cache.move_to_end(kb_id)
        while len(self._cache) > self.MAX_KB:
            self._cache.popitem(last=False)
        return entry

    def search(self, db: Session, kb_id: str, query: str, top_k: int = 20) -> list[SearchHit]:
        """Okapi BM25 检索；返回得分归一化到 0~1 的 SearchHit。"""
        entry = self._load(db, kb_id)
        if entry is None:
            return []
        q_terms = tokenize(query)
        if not q_terms or entry.avgdl <= 0:
            return []
        n = len(entry.chunk_ids)
        scores: list[float] = []
        for tf in entry.doc_freqs:
            dl = sum(tf.values())
            score = 0.0
            for term in q_terms:
                f = tf.get(term, 0)
                if not f:
                    continue
                # BM25 IDF：+1 防止负分；文档频率超过一半时仍保留微弱权重。
                idf = math.log(1 + (n - entry.df[term] + 0.5) / (entry.df[term] + 0.5))
                denom = f + self.K1 * (1 - self.B + self.B * dl / entry.avgdl)
                score += idf * (f * (self.K1 + 1)) / denom
            scores.append(score)
        k = min(top_k, len(scores))
        if k <= 0:
            return []
        max_score = max(scores) or 1.0
        idx = sorted(range(len(scores)), key=lambda i: -scores[i])[:k]
        return [
            SearchHit(
                chunk_id=entry.chunk_ids[i],
                document_id=entry.document_ids[i],
                content=entry.contents[i],
                page_no=entry.page_nos[i],
                score=scores[i] / max_score,  # 归一化，便于与余弦分数融合观察
                score_kind="bm25",
                # S3：keyword-only 命中在向量侧没有证据，dense_score 置 None
                # （阈值拒答按 dense 判定，不能把 BM25 归一化分数当余弦用）。
                dense_score=None,
            )
            for i in idx
            if scores[i] > 0
        ]


keyword_store = KeywordStore()
