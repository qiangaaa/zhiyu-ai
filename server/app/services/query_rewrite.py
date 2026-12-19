"""查询改写与元数据加权（D2 第二阶段）：规则化，不调 LLM。

为什么不调模型：本产品要内网交付、数据不出内网，而且检索是对话首字延迟的
前置环节，多一次模型往返等于首字延迟翻倍。这里只做确定性改写：

1. **归一化**：NFKC（全角→半角）、空白折叠、英文小写，让 `Ｐ３` 与 `p3` 等价；
2. **阶段/版本词抽取**：`P3`、`P3R1`、`V2.1`、`第三阶段`、`2024-12` 归一成
   `StageTag(exact, family)`——D2 的根因就是「p3 测试能不能签收」被 P2 阶段
   文档抢了 top1，光调 RRF 权重压不住（BM25 侧 P3 这类词还会被 df>50% 丢弃）；
3. **指代补全**：短问句含「这个/该/它/上述」等指代词时，把上一轮用户问句拼到
   前面，让 embedding 与 BM25 都能拿到实体（多轮对话的最小可用改写）。

元数据加权在融合之后做（`apply_metadata_boost`）：
- 查询带阶段词、文档名同阶段 → 加权；文档名是**另一阶段** → 降权；
- 查询实词命中文件名 → 轻度加权（文件名是人工写的，信噪比比正文高）。

刻意不做的：不硬编码任何测试题里的词（如「签收」「复测」），否则就是过拟合
当前评测集；上面三条都是通用规则。
"""
import re
import unicodedata
from dataclasses import dataclass, replace

from app.services.keyword_store import tokenize
from app.services.vector_store import SearchHit

# ---------------------------------------------------------------- 归一化

_WS_RE = re.compile(r"\s+")
# 全角标点 NFKC 后仍是中文标点，不影响切词；这里只额外处理全角空格。
_IDEOGRAPHIC_SPACE = "\u3000"


def normalize(text: str) -> str:
    """全角转半角、空白折叠、英文小写——用于**匹配**，不用于向量化原文。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = normalized.replace(_IDEOGRAPHIC_SPACE, " ")
    normalized = _WS_RE.sub(" ", normalized).strip()
    return normalized.lower()


# ---------------------------------------------------------------- 阶段/版本词

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}

# P3 / p3 / P3R1 / P-3（NFKC 后全角 Ｐ 已变 P）
_STAGE_RE = re.compile(r"(?<![a-z0-9])p(\d{1,2})(?:[.\-_ ]?r(\d{1,2}))?(?![a-z0-9])")
# V2 / V2.1 / v2.1.3
_VERSION_RE = re.compile(r"(?<![a-z0-9])v(\d{1,2}(?:\.\d{1,2})*)(?![a-z0-9])")
# 第三阶段 / 第2轮 / 第 3 版
_CN_STAGE_RE = re.compile(r"第\s*([一二三四五六七八九十百零〇\d]{1,3})\s*(阶段|轮|期|版)")
# 2024-12 / 2024年12月 / 2024/12（月份必须是 1~12 且后面不接数字，
# 否则 SKU2024-017 这类编号会被误判成「2024 年 1 月」）
_MONTH_RE = re.compile(r"(20\d{2})\s*[-年/.]\s*(\d{1,2})(?!\d)\s*月?")
# 2024年
_YEAR_RE = re.compile(r"(20\d{2})\s*年")
# 《书名》精确引用与第X条；法条常用中文数字，也兼容阿拉伯数字与空格。
_BOOK_TITLE_RE = re.compile(r"《([^》]{1,80})》")
_ARTICLE_RE = re.compile(
    r"第\s*([零〇一二两三四五六七八九十百千万\d]+)\s*条"
    r"(?:\s*之\s*([零〇一二三四五六七八九十百千万\d]+))?"
)
# 条文标题只认行首/换行后的“第X条[之一]”且后面必须是空白或常见标点；
# 正文里的“依照本法第X条…”只是交叉引用，不能算同一条文命中。
_ARTICLE_HEADING_RE = re.compile(
    # X3：兼容 Markdown 标题/引用/列表、加粗、括号包裹与常见标点；
    # 结构化 chunk 的“文件名 > 章节”前缀在 article_headings 里仅对首行单独处理。
    r"(?m)^[ \t]*(?:#{1,6}[ \t]*|>[ \t]*|[-*+][ \t]+)?(?:[（(][ \t]*)?(?:\*\*)?[ \t]*"
    r"第[ \t]*([零〇一二两三四五六七八九十百千万\d]+)[ \t]*条"
    r"(?:[ \t]*之[ \t]*([零〇一二三四五六七八九十百千万\d]+))?"
    r"(?=[ \t:：、.．，,（）()【\[《「『“\"*]|$)"
)
# 这些文件名片段太泛，未加书名号时不能仅凭子串命中就抢路由。
_GENERIC_BOOK_NAMES = frozenset({"制度", "手册", "规定", "办法", "通知", "指南", "说明", "文档"})


def _cn_number(text: str) -> str:
    """中文数字转阿拉伯数字串：十二→12、二十三→23、一百零二→102、3→3。"""
    if text.isdigit():
        return str(int(text))
    total = 0
    section = 0
    current = 0
    for char in text:
        if char in _CN_DIGITS or char == "两":
            current = _CN_DIGITS.get(char, 2)
        elif char == "十":
            section += (current or 1) * 10
            current = 0
        elif char == "百":
            section += (current or 1) * 100
            current = 0
        elif char == "千":
            section += (current or 1) * 1000
            current = 0
        elif char == "万":
            total += (section + current) * 10000
            section = 0
            current = 0
    return str(total + section + current)


def book_titles(text: str) -> tuple[str, ...]:
    """抽取查询里《书名》形式的精确书名；返回去重后的归一化书名。"""
    titles = [match.strip() for match in _BOOK_TITLE_RE.findall(normalize(text)) if match.strip()]
    return tuple(dict.fromkeys(titles))


def _article_source(text: str) -> str:
    """条文识别用文本：NFKC 归一但保留换行，才能判断是否位于行首。"""
    source = unicodedata.normalize("NFKC", text or "")
    return source.replace(_IDEOGRAPHIC_SPACE, " ")


def _article_key(match: re.Match[str]) -> str:
    """把“第577条之一”归一成带后缀的唯一键“577-1”；无后缀时返回“577”。"""
    number = int(_cn_number(match.group(1)))
    if number <= 0:
        return ""
    suffix = match.group(2)
    if suffix:
        suffix_number = _cn_number(suffix)
        if suffix_number:
            return f"{number}-{suffix_number}"
    return str(number)


def article_numbers(text: str) -> tuple[str, ...]:
    """抽取“第X条/第X条之一”并归一成保留后缀的字符串键（如 577、577-1）。

    用于查询侧提取，任意位置出现均可（用户可能写“依照第577条”）。
    不匹配“第几条”这种没有具体数字的问法。
    """
    numbers: list[str] = []
    for match in _ARTICLE_RE.finditer(_article_source(text)):
        key = _article_key(match)
        if key and key not in numbers:
            numbers.append(key)
    return tuple(numbers)


def article_headings(text: str) -> tuple[tuple[str, int], ...]:
    """只抽取条文标题位置（行首/换行后，条文号后带空白或标点）的条文键与偏移。

    用于知识库内容和元数据加权，排除正文里的“依照本法第X条”交叉引用。
    """
    headings: list[tuple[str, int]] = []
    source = _article_source(text)
    for match in _ARTICLE_HEADING_RE.finditer(source):
        key = _article_key(match)
        if key:
            headings.append((key, match.start()))
    # X3：仅处理第一行的结构化前缀（doc > section > 标题），正文任意 A > 第X条 不再误命中。
    first_line_end = source.find("\n")
    first_line = source if first_line_end < 0 else source[:first_line_end]
    first_segment = first_line.split(" > ", 1)[0].strip()
    # 结构化 KB 前缀来自 doc.filename，第一段应像带扩展名的文件名；
    # 普通正文首行“说明 A > 第X条”不能再被当作结构化前缀。
    if " > " in first_line and re.search(r"\.[A-Za-z0-9]{1,10}$", first_segment):
        section_title = first_line.rsplit(" > ", 1)[1]
        section_offset = len(first_line) - len(section_title)
        for match in _ARTICLE_HEADING_RE.finditer(section_title):
            key = _article_key(match)
            if key:
                headings.append((key, section_offset + match.start()))
    headings.sort(key=lambda item: item[1])
    return tuple(headings)


_LEGAL_INTENT_TERMS = (
    "法规", "法律", "法条", "法典", "司法解释", "判决", "合同编", "合同法",
    "劳动法", "刑法", "民法", "宪法", "行政法", "诉讼法", "治安管理",
)
_NAMED_RULE_RE = re.compile(r"(?:中华人民共和国)?[\u4e00-\u9fff]{4,}(?:条例|办法|规定|细则|章程)")


def is_legal_reference_query(text: str) -> bool:
    """S5：判断查询是否有明确书名/法规意图，供 exact 候选是否豁免拒答阈值使用。"""
    normalized = normalize(text or "")
    if book_titles(normalized):
        return True
    if _NAMED_RULE_RE.search(normalized):
        return True
    return any(term in normalized for term in _LEGAL_INTENT_TERMS)


def _book_name_variants(filename: str) -> tuple[str, ...]:
    """由文件名生成书名变体，容忍扩展名、年份括号与“中华人民共和国”前缀。"""
    name = normalize(filename or "")
    name = re.sub(r"\.[a-z0-9]{1,8}$", "", name)
    name = re.sub(r"（[^）]*）|\([^)]*\)", "", name)
    name = re.sub(r"[《》〈〉【】\[\]（）()\s]+", "", name)
    if not name:
        return ()
    variants = {name}
    if name.startswith("中华人民共和国") and len(name) > len("中华人民共和国"):
        variants.add(name[len("中华人民共和国"):])
    return tuple(v for v in variants if v and v not in _GENERIC_BOOK_NAMES)


def document_matches_book(query: str, filename: str) -> bool:
    """判断查询是否明确指向某个文档（按书名号书名或文件名变体子串）。

    刻意只做确定性规则、不调模型：法规/手册场景要靠书名稳定定位，不能把
    “《民法典》第577条”交给向量相似度碰运气。未加书名号时要求书名变体
    至少 2 字且不是“制度/手册”等泛词，避免普通提问被泛文件名抢路由。
    """
    normalized_query = normalize(query)
    if not normalized_query:
        return False
    plain_query = re.sub(r"[《》〈〉【】\[\]（）()\s]+", "", normalized_query)
    titles = book_titles(normalized_query)
    variants = _book_name_variants(filename)
    for title in titles:
        if not title:
            continue
        for variant in variants:
            if title in variant or variant in title:
                return True
    for variant in variants:
        if len(variant) >= 2 and variant in plain_query:
            return True
    return False


@dataclass(frozen=True)
class StageTag:
    """阶段/版本/日期标识。

    exact 是精确标识（p3r1、2024-12），family 是同族标识（p3、2024）。
    两级是为了避免「P3R1 与 P3 被判成冲突」——它们是同族，只算弱命中。
    kind 区分「文档阶段」与「日期」：只有阶段类才做冲突降权，
    日期只做正向匹配（问 2024 年的问题时不该把 2026 年的文档打死）。
    """
    exact: str
    family: str
    kind: str = "stage"


def stage_tags(text: str) -> list[StageTag]:
    """抽取文本里的阶段/版本/年月标识，按出现顺序去重。"""
    source = normalize(text)
    tags: list[StageTag] = []
    for match in _STAGE_RE.finditer(source):
        family = f"p{int(match.group(1))}"
        exact = family + (f"r{int(match.group(2))}" if match.group(2) else "")
        tags.append(StageTag(exact=exact, family=family))
    for match in _VERSION_RE.finditer(source):
        parts = [str(int(p)) for p in match.group(1).split(".")]
        tags.append(StageTag(exact="v" + ".".join(parts), family="v" + parts[0]))
    for match in _CN_STAGE_RE.finditer(source):
        label = f"第{_cn_number(match.group(1))}{match.group(2)}"
        tags.append(StageTag(exact=label, family=label))
    for match in _MONTH_RE.finditer(source):
        month = int(match.group(2))
        if 1 <= month <= 12:
            tags.append(StageTag(exact=f"{match.group(1)}-{month:02d}",
                                 family=match.group(1), kind="date"))
    for match in _YEAR_RE.finditer(source):
        tags.append(StageTag(exact=match.group(1), family=match.group(1), kind="date"))
    return list(dict.fromkeys(tags))


# ---------------------------------------------------------------- 改写

# 指代词：只收「一定是回指」的词。「该」「其」不收——「应该」「其他」会误触发。
_ANAPHORA = ("这个", "那个", "这份", "那份", "这款", "上述", "上面", "刚才", "前面",
             "它", "这些", "那些", "此文档", "此条")
_MAX_ANAPHORA_LEN = 24   # 只对短问句补全，长问句本身已带够实体
_MAX_PREV_LEN = 200      # 上一轮太长就不拼，避免污染向量


@dataclass(frozen=True)
class RewrittenQuery:
    """改写结果：text 用于 embedding/BM25/rerank，tags/terms 用于元数据加权。"""
    text: str
    original: str
    tags: tuple[StageTag, ...] = ()
    terms: tuple[str, ...] = ()
    used_history: bool = False
    # 精确引用：书名号书名与“第X条”条文号，供元数据加权和条文直查使用。
    books: tuple[str, ...] = ()
    articles: tuple[str, ...] = ()

    @property
    def families(self) -> set[str]:
        return {tag.family for tag in self.tags}

    @property
    def exacts(self) -> set[str]:
        return {tag.exact for tag in self.tags}


def _needs_context(query: str) -> bool:
    return len(query) <= _MAX_ANAPHORA_LEN and any(word in query for word in _ANAPHORA)


def rewrite(query: str, history_queries: list[str] | None = None) -> RewrittenQuery:
    """规则化改写：指代补全 + 阶段词继承。

    history_queries 按**由近到远**传（[上一轮, 上上轮]），只用最近一条。
    """
    original = normalize(query)
    previous = normalize(history_queries[0]) if history_queries else ""
    text = original
    used_history = False

    if previous and _needs_context(original) and len(previous) <= _MAX_PREV_LEN:
        text = f"{previous} {original}"
        used_history = True

    tags = stage_tags(text)
    # 阶段词继承：本轮没写阶段词、上一轮写了、且本轮是短追问（「那结论呢」），
    # 说明用户在同一个话题里追问，继承上一轮的阶段词做元数据加权。
    if previous and not stage_tags(original) and len(original) <= 20:
        inherited = stage_tags(previous)
        if inherited:
            tags = list(dict.fromkeys([*tags, *inherited]))
            used_history = True

    terms = tuple(dict.fromkeys(tokenize(text)))
    # 本轮原文带条文号时优先用本轮，避免上一轮条文号被拼进 text 后参与 exact 直查。
    # 只有本轮没有条文号（如“它怎么规定”）时才继承改写文本里的上一轮条号。
    articles = article_numbers(original) or article_numbers(text)
    return RewrittenQuery(
        text=text, original=original, tags=tuple(tags), terms=terms,
        used_history=used_history, books=book_titles(text), articles=articles,
    )


# ---------------------------------------------------------------- 元数据加权

def _name_coverage(terms: tuple[str, ...], name: str) -> float:
    """查询实词命中文件名的比例。

    只看长度 ≥2 的实词：`tokenize` 的编号规范化会把 `p3` 切成 `p`+`3`，
    单字既没有区分度也不该占分母。分母封顶 6，避免长问句把比例稀释到 0。
    阶段词本身不参与覆盖率——它走冲突/加权分支，否则等于变相加分。
    """
    usable = [term for term in terms if len(term) >= 2]
    if not usable or not name:
        return 0.0
    matched = sum(1 for term in usable if term in name)
    return min(1.0, matched / min(len(usable), 6))


def apply_metadata_boost(
    hits: list[SearchHit],
    doc_names: dict[str, str],
    rewritten: RewrittenQuery,
    *,
    stage_boost: float = 0.0,
    stage_family_boost: float = 0.0,
    stage_conflict: float = 0.4,
    name_boost: float = 0.3,
    book_boost: float = 0.0,
    article_boost: float = 0.0,
) -> list[SearchHit]:
    """按文档元数据（文件名）对融合结果加权，返回重排后的新列表。

    精确引用加权：查询命中书名（《书名》或文件名变体）与“第X条”时，
    分别提高同书切片和包含该条文的切片；只有两个信号都命中才会叠加
    到最高倍率。正值默认 0，由检索配置显式开启，便于淘汰线上止血。

    只调排序不改召回：被降权的切片仍在候选池里，只是往后排——避免因为
    文件名不含阶段词就把真正相关的正文彻底踢掉（元数据是弱信号，不是过滤器）。
    """
    if not hits:
        return hits
    query_exacts = rewritten.exacts
    query_families = rewritten.families
    # 冲突降权只看阶段类（p3/v2/第3阶段），日期类不参与——问 2024 年的问题时
    # 把 2026 年的文档直接乘 0.6，会误伤真正相关的内容。
    query_stage_families = {t.family for t in rewritten.tags if t.kind == "stage"}
    query_articles = set(rewritten.articles)
    boosted: list[SearchHit] = []
    for hit in hits:
        name = normalize(doc_names.get(hit.document_id, ""))
        multiplier = 1.0
        if name:
            doc_tags = stage_tags(name)
            doc_exacts = {tag.exact for tag in doc_tags}
            doc_families = {tag.family for tag in doc_tags}
            doc_stage_families = {tag.family for tag in doc_tags if tag.kind == "stage"}
            if query_exacts & doc_exacts:
                multiplier *= 1 + stage_boost
            elif query_families & doc_families:
                multiplier *= 1 + stage_family_boost
            elif query_stage_families and doc_stage_families:
                # 两边都写了阶段词但完全不同族：P3 的问题去命中 P2 的文档。
                multiplier *= 1 - stage_conflict
            coverage = _name_coverage(rewritten.terms, name)
            if coverage:
                multiplier *= 1 + name_boost * coverage
            # 书名/文件名变体命中，及切片正文包含目标条文号：两个独立精确信号。
            if book_boost and document_matches_book(rewritten.text, name):
                multiplier *= 1 + book_boost
            hit_articles = {key for key, _offset in article_headings(hit.content)}
            if article_boost and query_articles and query_articles & hit_articles:
                multiplier *= 1 + article_boost
        if abs(multiplier - 1.0) < 1e-9:
            boosted.append(hit)
            continue
        boosted.append(replace(
            hit, score=hit.score * multiplier, meta_boost=multiplier,
        ))
    # 确定性 tie-break：同分按 chunk_id，避免多次调用顺序漂移（同 vector_store）。
    boosted.sort(key=lambda h: (-h.score, h.chunk_id))
    return boosted
