"""F-01: embedding config errors must not masquerade as damaged documents."""
from app.services.document_service import _user_facing_error
from app.services.embedding import EmbeddingError


def test_embedding_dimension_error_is_exposed():
    exc = EmbeddingError("嵌入维度不匹配：期望 1024，实际 8")
    assert _user_facing_error(exc) == "嵌入维度不匹配：期望 1024，实际 8"


def test_generic_exception_stays_masked():
    exc = RuntimeError("sqlite3 path: D:/secret/uploads/x.pdf failed")
    msg = _user_facing_error(exc)
    assert "D:/secret" not in msg
    assert "文档解析失败" in msg
