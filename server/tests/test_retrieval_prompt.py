"""回归：应用提示词没有 {知识库检索结果} 时，检索片段也必须注入。"""
from app.services.retrieval_service import render_system_prompt


def test_retrieved_text_injected_without_placeholder():
    """提示词没写变量时自动追加，不能静默丢检索结果。"""
    out = render_system_prompt("你是助手，按知识库回答", "问题", "[1] 关键片段内容", "2026-12-14 10:00")
    assert "关键片段内容" in out
    assert "【知识库检索结果】" in out


def test_retrieved_text_injected_with_placeholder():
    """写了占位符时按原位替换，且不重复追加。"""
    out = render_system_prompt("规则{知识库检索结果}完", "问题", "[1] 片段", "2026-12-14 10:00")
    assert out.count("片段") == 1
    assert "【知识库检索结果】" not in out


"""回归：_build_messages 在提示词无占位符时也要把 refs 内容放进 system。"""
from app.services import retrieval_service  # noqa: E402
from app.services.chat_service import _build_messages  # noqa: E402


class _FakeResult:
    def scalars(self):
        return self

    def all(self):
        return []


class _FakeDb:
    def execute(self, _stmt):
        return _FakeResult()


class _FakeAssistant:
    system_prompt = "你是助手，依据知识库回答"


class _FakeConversation:
    id = "conv-test"
    summary = None


def test_build_messages_injects_ref_content_without_placeholder(monkeypatch):
    """完整走 _build_messages：refs 有内容时，system 必须包含片段。"""
    from app.services import chat_service

    monkeypatch.setattr(chat_service, "retrieval_service", retrieval_service)
    refs = [{
        "index": 1,
        "document_id": "doc-1",
        "chunk_id": "chunk-1",
        "page_no": None,
        "snippet": "关键片段",
        "content": "这是一段来自知识库的关键片段内容。",
        "score": 0.9,
        "score_kind": "cosine",
    }]
    messages = _build_messages(
        _FakeDb(), _FakeAssistant(), _FakeConversation(), "问题", refs=refs, max_tokens=2048,
    )
    assert messages[0]["role"] == "system"
    assert "这是一段来自知识库的关键片段内容。" in messages[0]["content"]
