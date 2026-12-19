"""通用对话身份与防幻觉提示词回归：翊鸣大模型 + 资料中识别单位名称 + 禁止编造统计。"""
from app.services import chat_service, general_knowledge_service
from app.services.vector_store import SearchHit


def _hit(content: str) -> SearchHit:
    """构造一条内部知识检索命中，供提示词单元测试使用。"""
    return SearchHit("chunk-1", "doc-1", content, 1, 0.9, "cosine", 0.9)


def test_prompt_names_yiming_and_unit_from_company_profile():
    """提示词应声明「翊鸣大模型」，并从资料中识别的公司名称作为服务对象。"""
    hits = [_hit(
        "星穹智算科技股份有限公司 公司概况\n"
        "公司名称：星穹智算科技股份有限公司（StellarCompute Technology Co., Ltd.）\n"
        "员工规模：1,860 人（截至上一财年末）"
    )]
    prompt, clipped = general_knowledge_service.build_system_prompt_and_hits(
        hits, "2026-12-19 20:00:00",
    )
    assert clipped
    assert "翊鸣大模型" in prompt
    assert "服务于星穹智算科技股份有限公司" in prompt
    assert "不要自称其他模型" in prompt
    # 防幻觉：明确禁止估算/编造片段中没有的统计数据与表格。
    assert "内部资料未覆盖" in prompt
    assert "不得估算、推测或编造" in prompt
    assert "统计表格" in prompt


def test_prompt_without_recognizable_unit_falls_back_to_ben_danwei():
    """资料中没有可识别单位名时，身份回退为“本单位”，不应瞎猜单位名称。"""
    hits = [_hit("住宿费按标准限额报销，超出部分自理。")]
    prompt, _ = general_knowledge_service.build_system_prompt_and_hits(
        hits, "2026-12-19 20:00:00",
    )
    assert "你是「翊鸣大模型」，是本单位部署的内部智能助手" in prompt
    assert "服务于" not in prompt


def test_unit_name_extraction_stops_at_parentheses_and_supports_first_line():
    """单位名称识别：显式字段优先并截断括号；首行机构全称也可识别；普通文本不误判。"""
    assert general_knowledge_service._unit_name_from_text(
        "公司名称：星穹智算科技股份有限公司（StellarCompute Technology Co., Ltd.）"
    ) == "星穹智算科技股份有限公司"
    assert general_knowledge_service._unit_name_from_text(
        "星穹智算科技股份有限公司 公司概况\n一、基本信息"
    ) == "星穹智算科技股份有限公司"
    assert general_knowledge_service._unit_name_from_text("本制度适用于全体员工。") is None


def test_general_language_prompt_has_identity_and_grounding_guard():
    """即使未命中任何知识库，通用对话也须声明身份并禁止对内部事实编造数字。"""
    prompt = chat_service.GENERAL_LANGUAGE_SYSTEM_PROMPT
    assert "翊鸣大模型" in prompt
    assert "内部资料未覆盖" in prompt
    assert "不得用通用知识、估算、推测或编造数字" in prompt
