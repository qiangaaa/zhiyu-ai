"""S2 结构化切块自检：章节路径、表格独立块、长答案不被拆散。"""
from app.services.parsing import (
    ParsedBlock,
    ParsedPage,
    _blocks_from_text,
    chunk_pages,
    chunk_pages_structured,
)


def test_markdown_sections_become_section_path():
    """Markdown 标题转成干净的 section_path，并作为每块前缀。"""
    text = "# 报销制度\n\n## 第二章 餐补\n第一类 30 元。\n\n## 第三章 交通\n打车可报销。"
    page = ParsedPage(page_no=None, text=text, blocks=_blocks_from_text(text))
    chunks = chunk_pages_structured([page], 200, 20, "报销样例.md")
    assert len(chunks) == 2
    assert chunks[0].section_path == "第二章 餐补"
    assert chunks[1].section_path == "第三章 交通"
    assert "报销样例.md > 第二章 餐补" in chunks[0].content
    assert "第一类 30 元" in chunks[0].content
    assert "打车可报销" in chunks[1].content


def test_table_row_is_standalone_chunk():
    """表格行独立成块并标记 content_type=table，列名: 值不拆散。"""
    blocks = [
        ParsedBlock("heading", "餐补标准", section_path="餐补标准"),
        ParsedBlock("table_row", "类别: 第5类；金额: 45元", section_path="餐补标准"),
        ParsedBlock("table_row", "类别: 第6类；金额: 60元", section_path="餐补标准"),
    ]
    page = ParsedPage(page_no=None, text="", blocks=blocks)
    chunks = chunk_pages_structured([page], 500, 50, "补贴表.md")
    tables = [c for c in chunks if c.content_type == "table"]
    assert len(tables) == 2
    assert "类别: 第5类；金额: 45元" in tables[0].content
    assert tables[0].section_path == "餐补标准"


def test_long_answer_not_split_across_chunks():
    """验收报告 L6：'第5类' 与 '45元' 必须在同一块（不硬切字符窗）。"""
    text = (
        "# 餐补制度\n\n## 标准\n"
        "第一类餐补 30 元。第二类餐补 40 元。第三类餐补 35 元。\n"
        "第 5 类餐补\n45 元，适用于出差人员。\n"
    )
    page = ParsedPage(page_no=None, text=text, blocks=_blocks_from_text(text))
    # 故意给很小的 chunk_size 逼迫切块，答案仍须完整在一块内。
    chunks = chunk_pages_structured([page], 120, 0, "餐补.md")
    joined = [c.content for c in chunks]
    assert any("第 5 类餐补" in c and "45 元" in c for c in joined), (
        f"答案被拆散：{joined}"
    )


def test_char_positions_recorded():
    """char_start/char_end 记录原文位置，便于回溯。"""
    blocks = [ParsedBlock("paragraph", "正文内容", char_start=10, char_end=14)]
    page = ParsedPage(page_no=1, text="正文内容", blocks=blocks)
    chunks = chunk_pages_structured([page], 500, 50)
    assert chunks[0].char_start == 10
    assert chunks[0].char_end == 14
    assert chunks[0].page_no == 1


def test_plain_page_without_blocks_still_chunks():
    """PDF/XLS 等无 blocks 的页面仍可切块（按句号/换行，不硬切）。"""
    page = ParsedPage(page_no=2, text="第一段内容。第二段内容。第三段内容。")
    chunks = chunk_pages_structured([page], 20, 0)
    assert chunks
    assert all(c.page_no == 2 for c in chunks)
    assert all(c.content_type == "text" for c in chunks)


def test_legacy_chunk_pages_unchanged():
    """旧切块函数保留兼容，不返回 S2 元数据。"""
    page = ParsedPage(page_no=None, text="甲乙丙丁戊己庚辛")
    chunks = chunk_pages([page], 4, 0)
    assert chunks
    assert all(c.section_path == "" and c.char_start is None for c in chunks)


def test_very_long_section_splits_on_sentences():
    """S3 验收：超长单节按句切，不再次拆散关键句。"""
    text = "# 制度\n\n## 超长章节\n" + "规定内容七十字以上。".join(
        [f"第{i}条事项说明。" for i in range(1, 30)]
    )
    page = ParsedPage(page_no=None, text=text, blocks=_blocks_from_text(text))
    chunks = chunk_pages_structured([page], 80, 0, "超长制度.md")
    assert chunks
    assert all("第" in c.content for c in chunks)
    # 每个「第N条事项说明。」都在同一块内完整出现，不被字符窗切开。
    all_content = "\n".join(c.content for c in chunks)
    for i in range(1, 30):
        assert f"第{i}条事项说明。" in all_content
    assert all(len(c.content) <= 130 for c in chunks)  # 前缀 + 正文，允许少量余量


def test_pure_title_stub_is_skipped():
    """S2 验收：与文件名重合的纯标题短片不占 top-k，短答案仍保留。"""
    stub = ParsedPage(page_no=None, text="费用标准表", blocks=[
        ParsedBlock("paragraph", "费用标准表", char_start=0, char_end=5),
    ])
    assert chunk_pages_structured([stub], 300, 50, "费用标准表.docx") == []

    answer = ParsedPage(page_no=None, text="住宿上限500元", blocks=[
        ParsedBlock("paragraph", "住宿上限500元", char_start=0, char_end=8),
    ])
    result = chunk_pages_structured([answer], 300, 50, "费用标准表.docx")
    assert len(result) == 1 and "500元" in result[0].content
