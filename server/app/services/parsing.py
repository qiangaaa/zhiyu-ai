"""文档解析与切片：PDF、DOCX、Markdown、TXT、表格、PPT、HTML 与 WPS。"""
import logging
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import BinaryIO

from pypdf import PdfReader

from app.core.responses import BizError

logger = logging.getLogger("zhiyu.parsing")

# 解析器数据源：本地路径或字节流。WPS 嗅探到 OOXML 内核后用流复用对应解析器。
DocSource = str | BinaryIO

# P1-1：解压炸弹防护。deflate 压缩比可达 ~1000:1，20MB 上传可解出 GB 级内容。
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 解压后总字节上限 200MB
MAX_ZIP_ENTRIES = 10_000  # 条目数上限
MAX_EXTRACTED_CHARS = 20_000_000  # 解析后总字符上限（约 20MB 文本）


def _guard_zip_bomb(source: DocSource) -> None:
    """解析 OOXML 前检查 zip 条目数与解压后总大小，超限抛 BizError。

    对路径与 BytesIO 都适用；非 zip 文件（PDF/TXT/老 XLS）跳过。
    """
    try:
        if isinstance(source, (str, Path)):
            if not zipfile.is_zipfile(source):
                return
            with zipfile.ZipFile(source) as zf:
                infos = zf.infolist()
        elif hasattr(source, "seek") and hasattr(source, "read"):
            pos = source.tell()
            source.seek(0)
            is_zip = zipfile.is_zipfile(source)
            source.seek(pos)
            if not is_zip:
                return
            with zipfile.ZipFile(source) as zf:
                infos = zf.infolist()
        else:
            return
    except (zipfile.BadZipFile, OSError, ValueError):
        return  # 损坏文件交给对应解析器报错，不在这里误判
    if len(infos) > MAX_ZIP_ENTRIES:
        raise BizError(400, f"文档内部结构异常：条目数超过 {MAX_ZIP_ENTRIES}")
    total = sum(info.file_size for info in infos)
    if total > MAX_UNCOMPRESSED_BYTES:
        raise BizError(400, f"文档解压后过大（{total // 1024 // 1024}MB），超过 {MAX_UNCOMPRESSED_BYTES // 1024 // 1024}MB 上限")


def _guard_extracted_size(doc: "ParsedDocument") -> "ParsedDocument":
    """解析后限制总字符数，超限抛 BizError，避免后续切片/嵌入 OOM。"""
    total = sum(len(page.text) for page in doc.pages)
    if total > MAX_EXTRACTED_CHARS:
        raise BizError(400, f"文档正文过长（{total} 字符），超过 {MAX_EXTRACTED_CHARS} 字符上限")
    return doc


class ScanOnlyPdfError(Exception):
    """PDF 无可提取文本（疑似扫描件），OCR 留待后续阶段。"""


@dataclass
class ParsedDocument:
    """解析结果：总页数、有文本页数与逐页内容。"""
    pages: list["ParsedPage"]
    page_count: int  # 总页数，含无可提取文本的页
    text_page_count: int  # 有文本的页数


@dataclass
class ParsedBlock:
    """结构块：S2 结构化切块的最小单位，保留类型与字符位置。

    kind: heading / paragraph / table_row / line
    section_path: 所属章节路径（标题堆叠，如「第二章 考勤管理」）
    """
    kind: str
    text: str
    char_start: int = 0
    char_end: int = 0
    section_path: str = ""


@dataclass
class ParsedPage:
    page_no: int | None
    text: str
    # 结构化块（可选）：解析器能保留结构时填写，切块器优先使用。
    blocks: list[ParsedBlock] | None = None


def _parse_docx(path: DocSource) -> ParsedDocument:
    """解析 DOCX 段落与表格，按 body 原始顺序输出，无法提取文本时报错。

    P1-3：原实现只取 doc.paragraphs，政策/制度类文档的表格文字会全部丢失，
    纯表格文档还会误报「无正文内容」。这里按 XML body 顺序遍历段落与表格。
    """
    from docx import Document
    from docx.document import Document as _Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(path)

    def iter_block_items(parent):
        """按文档顺序产出 Paragraph/Table（python-docx 官方推荐模式）。"""
        parent_elm = parent.element.body if isinstance(parent, _Document) else parent._element
        for child in parent_elm.iterchildren():
            if child.tag == qn("w:p"):
                yield Paragraph(child, parent)
            elif child.tag == qn("w:tbl"):
                yield Table(child, parent)

    parts: list[str] = []
    blocks: list[ParsedBlock] = []
    cursor = 0
    section_path = ""
    for block in iter_block_items(doc):
        if isinstance(block, Paragraph):
            value = block.text.strip()
            if not value:
                continue
            # S2：识别标题（Word 内置标题样式）→ 更新章节路径。
            style = (block.style.name or "") if block.style else ""
            is_heading = style.lower().startswith("heading") or style.startswith("标题")
            if is_heading:
                section_path = value
                blocks.append(ParsedBlock(
                    kind="heading", text=value, char_start=cursor,
                    char_end=cursor + len(value), section_path=section_path,
                ))
            else:
                blocks.append(ParsedBlock(
                    kind="paragraph", text=value, char_start=cursor,
                    char_end=cursor + len(value), section_path=section_path,
                ))
            parts.append(value)
            cursor += len(value) + 1
        else:  # Table
            rows = [[cell.text for cell in row.cells] for row in block.rows]
            # S2：表格逐行成块，展开为「列名: 值」，避免答案被表格整体拍平后拆散。
            if rows:
                header = [c.strip() for c in rows[0]]
                for row in rows[1:] or rows:
                    cells = ["" if c is None else str(c).strip() for c in row]
                    if not any(cells):
                        continue
                    if header and any(header) and row is not rows[0]:
                        value = "；".join(
                            f"{h}: {c}" for h, c in zip(header, cells) if c
                        )
                    else:
                        value = _rows_to_text([cells])
                    blocks.append(ParsedBlock(
                        kind="table_row", text=value, char_start=cursor,
                        char_end=cursor + len(value), section_path=section_path,
                    ))
                    parts.append(value)
                    cursor += len(value) + 1
    body = "\n".join(parts)
    if not body:
        raise ValueError("Word 文档无正文内容")
    return ParsedDocument(
        pages=[ParsedPage(page_no=None, text=body, blocks=blocks)],
        page_count=1, text_page_count=1,
    )


def parse_document(path: str, mime_type: str | None, filename: str) -> ParsedDocument:
    """按扩展名与 MIME 查注册表解析文档；未注册类型按纯文本兜底。"""
    lower = (filename or "").lower()
    if lower.endswith(".doc") and not lower.endswith(".docx"):
        raise BizError(400, "不支持旧版 .doc 格式，请另存为 .docx 后重试")

    # 先按扩展名命中；未命中时按 MIME 关键词推断。
    ext = next((e for e in PARSER_REGISTRY if lower.endswith(e)), None)
    if ext is None and mime_type:
        ext = next((e for hint, e in MIME_HINTS.items() if hint in mime_type.lower()), None)
    if ext is not None:
        # P1-1：所有 OOXML/WPS 解析前统一做解压炸弹检查。
        _guard_zip_bomb(path)
        return _guard_extracted_size(PARSER_REGISTRY[ext](path))
    return _guard_extracted_size(_parse_text(path))


def _parse_pdf(path: str) -> ParsedDocument:
    reader = PdfReader(path)
    total = len(reader.pages)
    pages: list[ParsedPage] = []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(ParsedPage(page_no=i, text=text))
    if not pages:
        raise ScanOnlyPdfError("该 PDF 无可提取文本，可能是扫描件；OCR 将在后续阶段支持")
    return ParsedDocument(pages=pages, page_count=total, text_page_count=len(pages))


def _parse_text(path: str) -> ParsedDocument:
    # GB18030 是 GBK 的超集，回退可覆盖中文 Windows 文本文件。
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read().strip()
    except UnicodeDecodeError:
        with open(path, "r", encoding="gb18030", errors="replace") as fh:
            text = fh.read().strip()
    if not text:
        raise ValueError("文件无正文内容")
    return ParsedDocument(
        pages=[ParsedPage(page_no=None, text=text, blocks=_blocks_from_text(text))],
        page_count=1, text_page_count=1,
    )


def _blocks_from_text(text: str) -> list[ParsedBlock]:
    """把纯文本/Markdown 按空行分段，识别 # 标题为 section_path（S2）。"""
    blocks: list[ParsedBlock] = []
    cursor = 0
    section_path = ""
    for para in text.split("\n"):
        value = para.strip()
        if not value:
            cursor += 1
            continue
        # Markdown 标题（# 开头）或纯文本标题行「第X章 XX」。
        is_heading = value.startswith("#") or bool(
            len(value) < 40 and ("章 " in value or "节 " in value)
        )
        if is_heading:
            section_path = value.lstrip("#").strip()
        blocks.append(ParsedBlock(
            kind="heading" if is_heading else "paragraph",
            text=value, char_start=cursor, char_end=cursor + len(value),
            section_path=section_path,
        ))
        cursor += len(para) + 1
    return blocks

def _rows_to_text(rows: list[list[object]]) -> str:
    """把二维表格拍平成「行 + 制表符分隔列」文本，供切片与检索。"""
    lines = []
    for row in rows:
        cells = ["" if c is None else str(c).strip() for c in row]
        # 丢掉整行为空的行，避免空白噪声进入向量。
        if any(cells):
            lines.append("\t".join(cells))
    return "\n".join(lines)


def _parse_csv(path: str) -> ParsedDocument:
    """解析 CSV：依次尝试 UTF-8 / GB18030，兼容中文 Excel 导出。"""
    import csv

    rows: list[list[object]] = []
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with open(path, "r", encoding=encoding, newline="") as fh:
                rows = [list(r) for r in csv.reader(fh)]
            break
        except UnicodeDecodeError:
            continue
    text = _rows_to_text(rows)
    if not text:
        raise ValueError("CSV 文件无内容")
    return ParsedDocument(pages=[ParsedPage(page_no=None, text=text)], page_count=1, text_page_count=1)


def _parse_xlsx(path: DocSource) -> ParsedDocument:
    """解析 XLSX：每个工作表作为一页，page_no 为工作表序号。"""
    import zipfile

    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile) as exc:
        raise ValueError("不是有效的 Excel 文件，请确认文件未损坏") from exc
    pages: list[ParsedPage] = []
    try:
        for sheet_no, ws in enumerate(wb.worksheets, start=1):
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            text = _rows_to_text(rows)
            if text:
                pages.append(ParsedPage(page_no=sheet_no, text=text))
    finally:
        wb.close()
    if not pages:
        raise ValueError("Excel 工作簿无有内容的工作表")
    return ParsedDocument(pages=pages, page_count=len(pages), text_page_count=len(pages))


def _parse_xls(path: str) -> ParsedDocument:
    """解析旧版 XLS：每个工作表作为一页（依赖 xlrd）。"""
    import xlrd

    book = xlrd.open_workbook(path)
    pages: list[ParsedPage] = []
    for sheet_no, sheet in enumerate(book.sheets(), start=1):
        rows = [sheet.row_values(r) for r in range(sheet.nrows)]
        text = _rows_to_text(rows)
        if text:
            pages.append(ParsedPage(page_no=sheet_no, text=text))
    if not pages:
        raise ValueError("Excel 工作簿无有内容的工作表")
    return ParsedDocument(pages=pages, page_count=len(pages), text_page_count=len(pages))


def _parse_pptx(path: DocSource) -> ParsedDocument:
    """解析 PPTX：每张幻灯片作为一页（依赖 python-pptx）。"""
    from pptx import Presentation

    prs = Presentation(path)
    pages: list[ParsedPage] = []
    for slide_no, slide in enumerate(prs.slides, start=1):
        texts: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                value = shape.text_frame.text.strip()
                if value:
                    texts.append(value)
            if getattr(shape, "has_table", False):
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                value = _rows_to_text(rows)
                if value:
                    texts.append(value)
        text = "\n".join(texts).strip()
        if text:
            pages.append(ParsedPage(page_no=slide_no, text=text))
    if not pages:
        raise ValueError("PPT 无有内容的幻灯片")
    return ParsedDocument(pages=pages, page_count=len(pages), text_page_count=len(pages))


class _HTMLTextExtractor(HTMLParser):
    """跳过 script/style，把可见文本按行收集。"""

    def __init__(self) -> None:
        super().__init__()
        self.skip_depth = 0
        self.lines: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style"}:
            self.skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        value = data.strip()
        if value:
            self.lines.append(value)


def _parse_html(path: str) -> ParsedDocument:
    """解析 HTML：去脚本与样式后按行取正文。"""
    raw = ""
    for encoding in ("utf-8", "gb18030"):
        try:
            with open(path, "r", encoding=encoding) as fh:
                raw = fh.read()
            break
        except UnicodeDecodeError:
            continue
    extractor = _HTMLTextExtractor()
    extractor.feed(raw)
    text = "\n".join(extractor.lines).strip()
    if not text:
        raise ValueError("HTML 无正文内容")
    return ParsedDocument(pages=[ParsedPage(page_no=None, text=text)], page_count=1, text_page_count=1)


def _sniff_wps_kind(data: bytes) -> str:
    """嗅探 WPS 文件的真实内核：docx / xlsx / pptx / ole2 / unknown。

    新版 WPS 保存的文件本质是 OOXML（zip 包，仅扩展名不同），
    老版则是 OLE2 二进制（魔数 D0 CF 11 E0 A1 B1 1A E1）。
    """
    import zipfile
    from io import BytesIO

    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(BytesIO(data)) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile as exc:
            raise ValueError("WPS 文件已损坏，无法解析") from exc
        for marker, kind in (
            ("word/document.xml", "docx"),
            ("xl/workbook.xml", "xlsx"),
            ("ppt/presentation.xml", "pptx"),
        ):
            if marker in names:
                return kind
        return "unknown"
    if data[:8] == bytes.fromhex("d0cf11e0a1b11ae1"):
        return "ole2"
    return "unknown"


def _parse_legacy_wps(path: str) -> ParsedDocument:
    """解析旧版 WPS Writer OLE2（Word-binary）文件。

    wps2md 只读取 Word 97-2003 兼容的 WordDocument 流；表格/图片/字段不在
    本次支持范围，但正文与标题层级足以进入知识库检索。解析失败时给出
    「另存为」指引，避免把损坏/加密文件误报成系统异常。
    """
    try:
        from wps2md import parse as wps_parse
    except ImportError as exc:
        raise ValueError("旧版 WPS 解析组件不可用，请升级服务或另存为 .docx 后重试") from exc
    try:
        legacy = wps_parse(path)
    except Exception as exc:  # noqa: BLE001 旧格式异常类型不稳定，统一转用户提示
        raise ValueError("旧版 WPS 文件解析失败，请用 WPS 另存为 .docx 后重试") from exc

    blocks: list[ParsedBlock] = []
    parts: list[str] = []
    cursor = 0
    section_path = ""
    for para in getattr(legacy, "paragraphs", []) or []:
        text = (getattr(para, "text", "") or "").strip()
        if not text:
            continue
        level = int(getattr(para, "heading_level", 0) or 0)
        if level > 0:
            section_path = text
        blocks.append(ParsedBlock(
            kind="heading" if level > 0 else "paragraph",
            text=text, char_start=cursor, char_end=cursor + len(text),
            section_path=section_path,
        ))
        parts.append(text)
        cursor += len(text) + 1
    body = "\n".join(parts).strip()
    if not body:
        body = (getattr(legacy, "main_text", "") or "").strip()
        if not body:
            raise ValueError("WPS 文档无正文内容")
        blocks = _blocks_from_text(body)
    return ParsedDocument(
        pages=[ParsedPage(page_no=None, text=body, blocks=blocks)],
        page_count=max(1, int(getattr(legacy, "num_pages", 0) or 1)),
        text_page_count=1,
    )


def _parse_wps(path: str) -> ParsedDocument:
    """解析 WPS 文档（.wps/.et/.dps）：嗅探内核后复用对应解析器。"""
    from io import BytesIO

    with open(path, "rb") as fh:
        data = fh.read()

    kind = _sniff_wps_kind(data)
    if kind in {"docx", "xlsx", "pptx"}:
        # P1-1：WPS 走 BytesIO 分支，绕过 parse_document 的守卫，这里补上。
        stream = BytesIO(data)
        _guard_zip_bomb(stream)
        parser = {"docx": _parse_docx, "xlsx": _parse_xlsx, "pptx": _parse_pptx}[kind]
        return parser(stream)
    if kind == "ole2":
        ext = Path(path).suffix.lower()
        if ext == ".wps":
            return _parse_legacy_wps(path)
        if ext == ".et":
            # 旧版 .et 通常是 BIFF/OLE2 表格，先复用已验收的 xls 解析器。
            try:
                return _parse_xls(path)
            except ImportError as exc:
                logger.warning("旧版 .et 解析组件不可用：%s", exc)
                raise ValueError("旧版 WPS 表格解析组件不可用，请用 WPS 另存为 .xlsx 后重试") from exc
            except Exception as exc:  # noqa: BLE001 xlrd 异常类型不稳定，保留原因并给差异化提示
                detail = str(exc).lower()
                logger.warning("旧版 .et OLE2 解析失败：%s: %s", type(exc).__name__, str(exc)[:200])
                if "encrypt" in detail or "password" in detail:
                    raise ValueError("旧版 WPS 表格已加密，请解密后用 WPS 另存为 .xlsx 再上传") from exc
                raise ValueError(
                    "旧版 WPS 表格解析失败（可能损坏、加密或不是有效的 BIFF 工作簿），"
                    "请用 WPS 另存为 .xlsx 后重试"
                ) from exc
        raise ValueError(
            "旧版 WPS 演示二进制格式暂不支持，请用 WPS 另存为 .pptx 后重试"
        )
    raise ValueError("无法识别的 WPS 文档格式，请另存为 docx/xlsx/pptx 后重试")


# 解析器注册表：扩展名/MIME 到解析函数的映射，新增格式只需注册，不改分支。
# key 为扩展名；MIME 匹配通过 MIME_HINTS 做二级查找。
PARSER_REGISTRY: dict[str, Callable[[str], ParsedDocument]] = {
    ".pdf": _parse_pdf,
    ".docx": _parse_docx,
    ".md": _parse_text,
    ".txt": _parse_text,
    ".csv": _parse_csv,
    ".xlsx": _parse_xlsx,
    ".xls": _parse_xls,
    ".pptx": _parse_pptx,
    ".html": _parse_html,
    ".htm": _parse_html,
    ".wps": _parse_wps,  # WPS 文字（新版为 docx 内核）
    ".et": _parse_wps,   # WPS 表格（新版为 xlsx 内核）
    ".dps": _parse_wps,  # WPS 演示（新版为 pptx 内核）
}
MIME_HINTS: dict[str, str] = {
    "application/pdf": ".pdf",
    "wordprocessingml": ".docx",
    "text/csv": ".csv",
    "spreadsheetml.sheet": ".xlsx",  # xlsx
    "application/vnd.ms-excel": ".xls",
    "presentationml.presentation": ".pptx",
    "text/html": ".html",
    "ms-wps": ".wps",
}


@dataclass
class Chunk:
    index: int
    content: str
    page_no: int | None
    # S2 结构化元数据（旧 chunk_pages 留空）
    section_path: str = ""
    char_start: int | None = None
    char_end: int | None = None
    content_type: str = "text"


# P1-2：单文档切片数硬上限。20MB 文本在 step=1 时会切出约 2000 万块，
# 全量 add + embed 会 OOM / 撑爆库；正常配置（chunk_size=500, overlap=50）
# 下 20MB 约 4 万块，5 万留有余量。
MAX_CHUNKS_PER_DOCUMENT = 50_000


def chunk_pages(pages: list[ParsedPage], chunk_size: int, overlap: int) -> list[Chunk]:
    """按字符窗口切片并保留页码；中文文本用句号等标点优先生效。"""
    chunks: list[Chunk] = []
    idx = 0
    step = max(1, chunk_size - overlap)
    for page in pages:
        text = page.text
        start = 0
        while start < len(text):
            piece = text[start:start + chunk_size].strip()
            if piece:
                chunks.append(Chunk(index=idx, content=piece, page_no=page.page_no))
                idx += 1
                if idx > MAX_CHUNKS_PER_DOCUMENT:
                    raise ValueError(
                        f"文档切片数超过上限 {MAX_CHUNKS_PER_DOCUMENT}；"
                        "请增大切片长度或减小重叠后重试"
                    )
            if start + chunk_size >= len(text):
                break
            start += step
    return chunks


def _split_long_block(block: ParsedBlock, limit: int) -> list[str]:
    """超长段落按标点/句子切分，绝不按字符硬切（避免拆散「第5类/45元」）。"""
    if len(block.text) <= limit:
        return [block.text]
    pieces: list[str] = []
    buf = ""
    # 优先在句末标点断开；退而求其次在分号/逗号断开。
    for ch in block.text:
        buf += ch
        if len(buf) >= limit and ch in "。！？；;":
            pieces.append(buf.strip())
            buf = ""
    if buf.strip():
        # 剩余仍超长（整段无标点）：按换行/空格切，最后才按字符切。
        if len(buf) > limit:
            for start in range(0, len(buf), limit):
                pieces.append(buf[start:start + limit].strip())
        else:
            pieces.append(buf.strip())
    return [p for p in pieces if p]


def chunk_pages_structured(
    pages: list[ParsedPage],
    chunk_size: int,
    overlap: int,
    doc_name: str = "",
) -> list[Chunk]:
    """S2 结构化切块：按标题分章节、段落/表格行聚合，保留出处元数据。

    - 有 blocks（DOCX/MD/TXT）时：按章节聚合段落，标题作为 section_path；
      表格行独立成块（不会被拆散），content_type='table'。
    - 无 blocks（PDF/XLS/PPT）时：退回按空行/句号边界切文本，不硬切字符窗。
    - 每块内容前缀拼「文档名 > 章节路径」，既提升检索也让人能看出处。
    - chunk_size 是字符数上限（沿用 KB 配置），overlap 仅作为软重叠参考。
    """
    limit = max(100, chunk_size)
    chunks: list[Chunk] = []
    idx = 0

    def emit(text: str, page_no: int | None, section: str, start: int, end: int, ctype: str) -> None:
        nonlocal idx
        if idx >= MAX_CHUNKS_PER_DOCUMENT:
            raise ValueError(
                f"文档切片数超过上限 {MAX_CHUNKS_PER_DOCUMENT}；"
                "请增大切片长度或减小重叠后重试"
            )
        # S2 验收 S2：纯标题短片（如只有「费用标准表」）信息量低，占 top-k。
        # 只在「正文很短且与文件名高度重合」时跳过——短答案（如「500元」）不受影响。
        body_clean = text.strip().replace("\n", "")
        name_stem = doc_name.rsplit(".", 1)[0] if doc_name else ""
        if (
            len(body_clean) < 20
            and name_stem
            and body_clean == name_stem  # 仅完全同名才算纯标题片，不误杀短文档
        ):
            return
        prefix = ""
        if doc_name:
            prefix = doc_name
            if section:
                prefix += f" > {section}"
        elif section:
            prefix = section
        content = f"{prefix}\n{text}" if prefix else text
        chunks.append(Chunk(
            index=idx, content=content, page_no=page_no,
            section_path=section, char_start=start, char_end=end,
            content_type=ctype,
        ))
        idx += 1

    for page in pages:
        if page.blocks:
            section = ""
            buf: list[str] = []
            buf_start = 0
            buf_end = 0
            buf_type = "text"

            def flush() -> None:
                nonlocal buf, buf_start, buf_end, buf_type
                if buf:
                    emit("\n".join(buf), page.page_no, section, buf_start, buf_end, buf_type)
                    buf = []

            for block in page.blocks:
                if block.kind == "heading":
                    flush()
                    # 用清理后的 section_path（去掉 Markdown # 标记），不用原始标题文本。
                    section = block.section_path or block.text
                    continue
                # 表格行独立成块，保证「列名: 值」不被拆散。
                if block.kind == "table_row":
                    flush()
                    emit(block.text, page.page_no, section,
                         block.char_start, block.char_end, "table")
                    continue
                # 段落：长段落按标点切；短段落聚合到 limit。
                pieces = _split_long_block(block, limit)
                for piece in pieces:
                    if buf and sum(len(p) for p in buf) + len(piece) > limit:
                        flush()
                    if not buf:
                        buf_start = block.char_start
                        buf_type = "text"
                    buf.append(piece)
                    buf_end = block.char_end
            flush()
        else:
            # 无结构信息：按空行分段，段内超长按句子切（PDF 文本常带换行）。
            text = page.text
            buf: list[str] = []
            buf_start = 0
            buf_end = 0
            cursor = 0

            def flush_plain() -> None:
                nonlocal buf
                if buf:
                    emit("\n".join(buf), page.page_no, "", buf_start, buf_end, "text")
                    buf = []

            for para in text.split("\n"):
                value = para.strip()
                if not value:
                    cursor += 1
                    continue
                for piece in _split_long_block(ParsedBlock("line", value), limit):
                    if buf and sum(len(p) for p in buf) + len(piece) > limit:
                        flush_plain()
                    if not buf:
                        buf_start = cursor
                    buf.append(piece)
                    buf_end = cursor + len(value)
                cursor += len(para) + 1
            flush_plain()
    return chunks
