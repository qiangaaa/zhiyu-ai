"""文档解析新增格式的自检：CSV / XLSX / XLS / PPTX / HTML。

用各格式官方库生成真实文件，验证 parse_document 按扩展名分派、
分页语义（表格按工作表、PPT 按幻灯片）与中文编码兼容。
"""
from pathlib import Path

import pytest

from app.services import parsing
from app.services.parsing import parse_document


def test_registry_and_mime_hints_cover_new_formats():
    """新格式必须同时注册扩展名与 MIME 推断。"""
    for ext in (".csv", ".xlsx", ".xls", ".pptx", ".html", ".htm"):
        assert ext in parsing.PARSER_REGISTRY
    for hint in ("text/csv", "spreadsheetml.sheet", "application/vnd.ms-excel",
                 "presentationml.presentation", "text/html"):
        assert hint in parsing.MIME_HINTS


def test_parse_csv_utf8(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("姓名,年龄\n张三,28\n李四,31\n", encoding="utf-8")
    doc = parse_document(str(path), "text/csv", "data.csv")
    assert doc.page_count == 1
    assert "张三\t28" in doc.pages[0].text
    assert doc.pages[0].page_no is None


def test_parse_csv_gb18030(tmp_path):
    """中文 Windows 导出的 GB18030 CSV 也能解析。"""
    path = tmp_path / "gb.csv"
    path.write_bytes("名称,值\n测试,中文\n".encode("gb18030"))
    doc = parse_document(str(path), "text/csv", "gb.csv")
    assert "测试\t中文" in doc.pages[0].text


def test_parse_xlsx_multiple_sheets(tmp_path):
    from openpyxl import Workbook

    path = tmp_path / "book.xlsx"
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "第一页"
    ws1.append(["产品", "价格"])
    ws1.append(["甲", 100])
    ws2 = wb.create_sheet("第二页")
    ws2.append(["地区", "销量"])
    ws2.append(["华东", 55])
    wb.save(path)

    doc = parse_document(str(path), None, "book.xlsx")
    assert doc.page_count == 2  # 每个工作表一页
    assert [p.page_no for p in doc.pages] == [1, 2]
    assert "甲\t100" in doc.pages[0].text
    assert "华东\t55" in doc.pages[1].text


def test_parse_xls(tmp_path):
    xlwt = pytest.importorskip("xlwt", reason="xls fixture 生成需要 xlwt（仅测试依赖）")
    path = tmp_path / "old.xls"
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Sheet1")
    ws.write(0, 0, "姓名")
    ws.write(0, 1, "城市")
    ws.write(1, 0, "王五")
    ws.write(1, 1, "上海")
    wb.save(str(path))

    doc = parse_document(str(path), "application/vnd.ms-excel", "old.xls")
    assert doc.page_count == 1
    assert "王五\t上海" in doc.pages[0].text


def test_parse_pptx_by_slide(tmp_path):
    from pptx import Presentation

    path = tmp_path / "deck.pptx"
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[6])
    s1.shapes.add_textbox(0, 0, 100, 100).text_frame.text = "第一页标题"
    s2 = prs.slides.add_slide(prs.slide_layouts[6])
    s2.shapes.add_textbox(0, 0, 100, 100).text_frame.text = "第二页要点"
    prs.save(str(path))

    doc = parse_document(str(path), None, "deck.pptx")
    assert doc.page_count == 2
    assert [p.page_no for p in doc.pages] == [1, 2]
    assert "第一页标题" in doc.pages[0].text
    assert "第二页要点" in doc.pages[1].text


def test_parse_html_strips_script_and_style(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><head><style>.a{color:red}</style><script>alert(1)</script></head>"
        "<body><h1>产品说明</h1><p>这是正文内容</p><p>第二段</p></body></html>",
        encoding="utf-8",
    )
    doc = parse_document(str(path), "text/html", "page.html")
    assert doc.page_count == 1
    text = doc.pages[0].text
    assert "产品说明" in text and "这是正文内容" in text and "第二段" in text
    assert "alert" not in text
    assert "color:red" not in text


def test_parse_by_mime_when_extension_missing(tmp_path):
    """无扩展名时按 MIME 关键词命中解析器（HTML 走文本读取，不挑扩展名）。"""
    path = tmp_path / "noext"
    path.write_text("<html><body><p>按 MIME 识别的正文</p></body></html>", encoding="utf-8")
    doc = parse_document(str(path), "text/html; charset=utf-8", "noext")
    assert "按 MIME 识别的正文" in doc.pages[0].text


def test_empty_spreadsheet_raises_value_error(tmp_path):
    from openpyxl import Workbook

    path = tmp_path / "empty.xlsx"
    Workbook().save(path)
    with pytest.raises(ValueError, match="无有内容的工作表"):
        parse_document(str(path), None, "empty.xlsx")


def test_parse_wps_text_docx_core(tmp_path):
    """新版 WPS 文字是 docx 内核，仅扩展名不同。"""
    from docx import Document

    path = tmp_path / "report.wps"
    doc = Document()
    doc.add_paragraph("WPS 写的正文")
    doc.add_paragraph("第二段内容")
    doc.save(str(path))  # 存成 .wps，内核仍是 docx
    parsed = parse_document(str(path), None, "report.wps")
    assert "WPS 写的正文" in parsed.pages[0].text


def test_parse_wps_spreadsheet_xlsx_core(tmp_path):
    """WPS 表格 .et 是 xlsx 内核，按工作表分页。"""
    from openpyxl import Workbook

    path = tmp_path / "data.et"
    wb = Workbook()
    wb.active.append(["项目", "数值"])
    wb.active.append(["甲", 12])
    wb.save(path)
    parsed = parse_document(str(path), None, "data.et")
    assert parsed.page_count == 1
    assert "甲\t12" in parsed.pages[0].text


def test_parse_wps_presentation_pptx_core(tmp_path):
    """WPS 演示 .dps 是 pptx 内核，按幻灯片分页。"""
    from pptx import Presentation

    path = tmp_path / "slides.dps"
    prs = Presentation()
    for i in (1, 2):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_textbox(0, 0, 100, 100).text_frame.text = f"第{i}张"
    prs.save(str(path))
    parsed = parse_document(str(path), None, "slides.dps")
    assert parsed.page_count == 2
    assert "第1张" in parsed.pages[0].text


def test_parse_wps_old_ole2_gives_actionable_error(tmp_path):
    """损坏的旧版 WPS OLE2 无法解析，仍应提示另存为而非「文件损坏」。"""
    path = tmp_path / "old.wps"
    path.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"binary")
    with pytest.raises(ValueError, match="另存为"):
        parse_document(str(path), None, "old.wps")


def test_parse_legacy_wps_ole2_text_and_headings():
    """真实旧版 WPS Writer OLE2 文件应能读出正文与标题层级。"""
    fixture = Path(__file__).parent / "fixtures" / "legacy-wps.wps"
    parsed = parse_document(str(fixture), None, "legacy-wps.wps")
    assert parsed.page_count >= 1
    assert "春季露营活动指南" in parsed.pages[0].text
    assert any(
        block.kind == "heading" and "春季露营活动指南" in block.text
        for block in parsed.pages[0].blocks or []
    )


def test_sniff_wps_kind_all_branches(tmp_path):
    """_sniff_wps_kind：OOXML 三种内核 + OLE2 + 未知 + 坏 zip。"""
    import zipfile
    from io import BytesIO

    from app.services.parsing import _sniff_wps_kind

    def zip_bytes(marker: str) -> bytes:
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(marker, "x")
        return buf.getvalue()

    assert _sniff_wps_kind(zip_bytes("word/document.xml")) == "docx"
    assert _sniff_wps_kind(zip_bytes("xl/workbook.xml")) == "xlsx"
    assert _sniff_wps_kind(zip_bytes("ppt/presentation.xml")) == "pptx"
    assert _sniff_wps_kind(bytes.fromhex("d0cf11e0a1b11ae1") + b"x") == "ole2"
    assert _sniff_wps_kind(b"random bytes") == "unknown"
    assert _sniff_wps_kind(zip_bytes("other.xml")) == "unknown"
    with pytest.raises(ValueError, match="已损坏"):
        _sniff_wps_kind(b"PK" + b"garbage-not-a-zip")


def test_bad_xlsx_gives_friendly_error(tmp_path):
    """伪造的 xlsx 应返回「不是有效的 Excel 文件」，而非通用兜底。"""
    path = tmp_path / "bad.xlsx"
    path.write_bytes(b"PK\x03\x04this is not really a workbook")
    with pytest.raises(ValueError, match="不是有效的 Excel 文件"):
        parse_document(str(path), None, "bad.xlsx")


def test_docx_table_text_is_parsed_in_body_order(tmp_path):
    """P1-3：DOCX 表格文字必须解析出来，且与段落保持 body 顺序。"""
    from docx import Document

    doc = Document()
    doc.add_paragraph("前言")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "金额"
    table.cell(1, 0).text = "差旅"
    table.cell(1, 1).text = "500"
    path = tmp_path / "with_table.docx"
    doc.save(path)

    parsed = parse_document(str(path), None, "with_table.docx")
    text = parsed.pages[0].text
    assert "前言" in text
    assert "项目" in text and "金额" in text and "差旅" in text and "500" in text
    assert text.index("前言") < text.index("项目")


def test_docx_table_only_document_parses(tmp_path):
    """P1-3：纯表格文档不再误报「无正文内容」。"""
    from docx import Document

    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "只有表格"
    path = tmp_path / "table_only.docx"
    doc.save(path)
    parsed = parse_document(str(path), None, "table_only.docx")
    assert "只有表格" in parsed.pages[0].text


def test_zip_bomb_is_rejected(tmp_path):
    """P1-1：解压后超过上限的 zip 在解析前被拒绝。"""
    import zipfile

    from app.core.responses import BizError
    from app.services import parsing

    path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 5MB 高度可压缩内容，压缩后极小，解压后超限（把阈值临时调低避免造 200MB）
        zf.writestr("word/document.xml", b"A" * (5 * 1024 * 1024))
    original = parsing.MAX_UNCOMPRESSED_BYTES
    parsing.MAX_UNCOMPRESSED_BYTES = 1024 * 1024
    try:
        with pytest.raises(BizError, match="解压后过大"):
            parse_document(str(path), None, "bomb.docx")
    finally:
        parsing.MAX_UNCOMPRESSED_BYTES = original


def test_chunk_count_hard_limit(tmp_path):
    """P1-2：切片数超过硬上限时拒绝，避免 step=1 造成块数爆炸。"""
    from app.services import parsing

    original = parsing.MAX_CHUNKS_PER_DOCUMENT
    parsing.MAX_CHUNKS_PER_DOCUMENT = 3
    try:
        pages = [parsing.ParsedPage(page_no=None, text="甲乙丙丁戊己")]
        with pytest.raises(ValueError, match="切片数超过上限"):
            parsing.chunk_pages(pages, chunk_size=1, overlap=0)
    finally:
        parsing.MAX_CHUNKS_PER_DOCUMENT = original


def test_kb_schema_rejects_large_overlap():
    """P1-2：overlap 超过 chunk_size 一半被 Schema 拒绝。"""
    from pydantic import ValidationError

    from app.schemas.kb import KnowledgeBaseCreate

    with pytest.raises(ValidationError, match="一半"):
        KnowledgeBaseCreate(name="x", chunk_size=500, chunk_overlap=499)
    ok = KnowledgeBaseCreate(name="x", chunk_size=500, chunk_overlap=250)
    assert ok.chunk_overlap == 250
