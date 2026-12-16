"""P1 acceptance tests: KB CRUD, document pipeline, retrieval, model providers."""
import io
from pathlib import Path

from app.core.config import settings
from app.core.database import get_db

KB = "/api/v1/knowledge-bases"
MODELS = "/api/v1/model-providers"


def _login(client, seeded_admin):
    r = client.post("/api/v1/auth/login", json={
        "username": seeded_admin["username"], "password": seeded_admin["password"],
    })
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _create_kb(client, headers, name="测试知识库"):
    r = client.post(KB, json={"name": name, "description": "集成测试"}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["data"]["id"]


def test_kb_crud(client, seeded_admin):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    assert client.get(KB, headers=h).json()["data"][0]["name"] == "测试知识库"
    assert client.get(f"{KB}/{kb_id}", headers=h).status_code == 200
    r = client.patch(f"{KB}/{kb_id}", json={"name": "改名"}, headers=h)
    assert r.status_code == 200 and r.json()["data"]["name"] == "改名"
    assert client.delete(f"{KB}/{kb_id}", headers=h).status_code == 200
    assert client.get(f"{KB}/{kb_id}", headers=h).status_code == 404


def test_kb_isolation(client, seeded_admin):
    """A second user must not see the first user's KB."""
    h1 = _login(client, seeded_admin)
    kb_id = _create_kb(client, h1)
    client.post("/api/v1/auth/register", json={
        "username": "other", "display_name": "其他人", "password": "Other@123",
        "invite_code": settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    r = client.post("/api/v1/auth/login", json={"username": "other", "password": "Other@123"})
    h2 = {"Authorization": f"Bearer {r.json()['data']['access_token']}"}
    assert client.get(KB, headers=h2).json()["data"] == []
    assert client.get(f"{KB}/{kb_id}", headers=h2).status_code == 404


def test_document_pipeline_txt(client, seeded_admin, tmp_path, monkeypatch):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))

    text = "知语 AI 是本地部署的智能平台。\n售后服务规范规定七天无理由退货。\n退货需要商品完好。"
    files = [("files", ("faq.txt", io.BytesIO(text.encode("utf-8")), "text/plain"))]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 200, r.text
    doc_id = r.json()["data"][0]["document_id"]

    doc = client.get(f"/api/v1/documents/{doc_id}", headers=h).json()["data"]
    assert doc["status"] == "ready", doc
    assert doc["chunk_count"] >= 1

    search = client.post("/api/v1/retrieval/search", json={
        "kb_id": kb_id, "query": "退货流程", "top_k": 3,
    }, headers=h)
    assert search.status_code == 200, search.text
    hits = search.json()["data"]
    assert len(hits) >= 1
    assert hits[0]["content"]
    assert 0 <= hits[0]["score"] <= 1


def test_document_pipeline_legacy_wps(client, seeded_admin, tmp_path, monkeypatch):
    """旧版 WPS Writer OLE2 文件可走完整上传→解析→切片→嵌入流水线。"""
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h, "旧版 WPS 库")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    fixture = Path(__file__).parent / "fixtures" / "legacy-wps.wps"
    with fixture.open("rb") as fh:
        response = client.post(
            f"{KB}/{kb_id}/documents",
            files=[("files", ("legacy-wps.wps", fh, "application/vnd.ms-works"))],
            headers=h,
        )
    assert response.status_code == 200, response.text
    doc_id = response.json()["data"][0]["document_id"]
    doc = client.get(f"/api/v1/documents/{doc_id}", headers=h).json()["data"]
    assert doc["status"] == "ready", doc
    assert doc["chunk_count"] >= 1


def test_document_pipeline_markdown(client, seeded_admin, tmp_path, monkeypatch):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h, "MD库")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    md = "# 指南\n\n第一步：登录系统。\n第二步：创建知识库。"
    files = [("files", ("guide.md", io.BytesIO(md.encode("utf-8")), "text/markdown"))]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 200
    assert r.json()["data"][0]["filename"] == "guide.md"


def test_document_pipeline_csv_and_html(client, seeded_admin, tmp_path, monkeypatch):
    """新增格式：CSV / HTML 能过白名单、解析、切片并被检索到。"""
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h, "表格网页库")
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))

    csv = "产品,特点\n知语AI,本地部署\n售后服务,七天无理由退货\n"
    html = "<html><body><h1>退换货说明</h1><p>商品完好可七天无理由退货</p></body></html>"
    files = [
        ("files", ("products.csv", io.BytesIO(csv.encode("utf-8")), "text/csv")),
        ("files", ("policy.html", io.BytesIO(html.encode("utf-8")), "text/html")),
    ]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]) == 2

    for item in r.json()["data"]:
        doc = client.get(f"/api/v1/documents/{item['document_id']}", headers=h).json()["data"]
        assert doc["status"] == "ready", doc
        assert doc["chunk_count"] >= 1

    search = client.post("/api/v1/retrieval/search", json={
        "kb_id": kb_id, "query": "七天无理由退货", "top_k": 5,
    }, headers=h)
    assert search.status_code == 200, search.text
    assert any("退货" in hit["content"] for hit in search.json()["data"])


def test_reject_bad_extension(client, seeded_admin, tmp_path, monkeypatch):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    files = [("files", ("bad.exe", io.BytesIO(b"binary"), "application/octet-stream"))]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 400


def test_reject_oversized_file(client, seeded_admin, tmp_path, monkeypatch):
    """20MB 上限：测试里调小阈值，避免构造大文件。"""
    from app.api.v1 import kb as kb_api

    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(kb_api, "MAX_FILE_BYTES", 16)
    files = [("files", ("big.txt", io.BytesIO(b"x" * 32), "text/plain"))]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 400
    assert "文件过大" in r.json()["message"]


def test_provider_crud_and_ssrf(client, seeded_admin):
    h = _login(client, seeded_admin)
    r = client.post(MODELS, json={
        "name": "本地 vLLM", "base_url": "http://127.0.0.1:10086/v1",
    }, headers=h)
    assert r.status_code == 200, r.text
    pid = r.json()["data"]["id"]
    assert any(p["id"] == pid for p in client.get(MODELS, headers=h).json()["data"])

    # SSRF：外部域名必须被拒绝。
    bad = client.post(MODELS, json={
        "name": "外部", "base_url": "http://evil.example.com/v1",
    }, headers=h)
    assert bad.status_code == 400

    assert client.patch(f"{MODELS}/{pid}", json={"enabled": False}, headers=h).status_code == 200
    assert client.delete(f"{MODELS}/{pid}", headers=h).status_code == 200


def test_manual_model_and_filter(client, seeded_admin):
    h = _login(client, seeded_admin)
    p = client.post(MODELS, json={"name": "P", "base_url": "http://127.0.0.1:1234/v1"}, headers=h).json()["data"]
    m = client.post("/api/v1/models", json={
        "provider_id": p["id"], "model_name": "qwen-test", "capability": "LLM",
    }, headers=h)
    assert m.status_code == 200, m.text
    models = client.get("/api/v1/models?capability=LLM", headers=h).json()["data"]
    assert any(x["model_name"] == "qwen-test" for x in models)
    assert client.get("/api/v1/models?capability=RERANK", headers=h).json()["data"] == []


def test_a1_member_cannot_write_providers(client, seeded_admin):
    """A1: normal members must get 403 on provider/model writes."""
    h_admin = _login(client, seeded_admin)
    # 创建普通成员
    reg = client.post("/api/v1/auth/register", json={
        "username": "member1", "display_name": "成员", "password": "Member@123",
        "invite_code": settings.registration_invite_code,
        "security_question": "测试", "security_answer": "答案",
    })
    assert reg.status_code == 200
    r = client.post("/api/v1/auth/login", json={"username": "member1", "password": "Member@123"})
    h_member = {"Authorization": f"Bearer {r.json()['data']['access_token']}"}

    assert client.post(MODELS, json={"name": "X", "base_url": "http://127.0.0.1:1/v1"}, headers=h_member).status_code == 403
    assert client.get(MODELS, headers=h_member).status_code == 200  # 读操作保持开放
    p = client.post(MODELS, json={"name": "AdminP", "base_url": "http://127.0.0.1:1/v1"}, headers=h_admin).json()["data"]
    assert client.delete(f"{MODELS}/{p['id']}", headers=h_member).status_code == 403
    assert client.post("/api/v1/models", json={"provider_id": p["id"], "model_name": "m"}, headers=h_member).status_code == 403


def test_a2_discover_path_no_double_v1(client, seeded_admin, monkeypatch):
    """A2: base_url ending in /v1 must not produce /v1/v1/models."""
    from app.api.v1 import models as models_api
    from app.adapters.openai_compatible import OpenAICompatibleProvider

    seen = {}

    async def fake_discover(base_url, api_key=None):
        seen["path"] = OpenAICompatibleProvider(base_url, api_key).models_path
        return [{"model_name": "qwen-a2"}]

    monkeypatch.setattr(models_api, "discover_models", fake_discover)
    h = _login(client, seeded_admin)
    p = client.post(MODELS, json={"name": "A2", "base_url": "http://127.0.0.1:9999/v1"}, headers=h).json()["data"]
    r = client.post("/api/v1/models/discover", json={"provider_id": p["id"]}, headers=h)
    assert r.status_code == 200, r.text
    assert seen["path"] == "http://127.0.0.1:9999/v1/models"
    assert "/v1/v1/" not in seen["path"]


def test_b1_patch_blank_name_422(client, seeded_admin):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    assert client.patch(f"{KB}/{kb_id}", json={"name": "   "}, headers=h).status_code == 422
    assert client.patch(f"{KB}/{kb_id}", json={"name": ""}, headers=h).status_code == 422


def test_b2_doc_rejected(client, seeded_admin, tmp_path, monkeypatch):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    files = [("files", ("legacy.doc", io.BytesIO(b"old"), "application/msword"))]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 400
    assert ".docx" in r.json()["message"]


def test_b6_delete_kb_removes_directory(client, seeded_admin, tmp_path, monkeypatch):
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    text = "用于目录清理测试的文档内容。"
    files = [("files", ("a.txt", io.BytesIO(text.encode()), "text/plain"))]
    client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    kb_dir = tmp_path / "uploads" / kb_id
    assert kb_dir.exists()
    assert client.delete(f"{KB}/{kb_id}", headers=h).status_code == 200
    assert not kb_dir.exists()


def test_b5_invalid_capability_422(client, seeded_admin):
    h = _login(client, seeded_admin)
    p = client.post(MODELS, json={"name": "C", "base_url": "http://127.0.0.1:1/v1"}, headers=h).json()["data"]
    r = client.post("/api/v1/models", json={"provider_id": p["id"], "model_name": "m", "capability": "NOPE"}, headers=h)
    assert r.status_code == 422


def test_a1_patch_capability_conflict_409(client, seeded_admin):
    """A1: changing capability onto a taken (provider, name, capability) -> 409, not 500."""
    h = _login(client, seeded_admin)
    p = client.post(MODELS, json={"name": "Dup", "base_url": "http://127.0.0.1:1/v1"}, headers=h).json()["data"]
    m1 = client.post("/api/v1/models", json={"provider_id": p["id"], "model_name": "dup", "capability": "LLM"}, headers=h).json()["data"]
    m2 = client.post("/api/v1/models", json={"provider_id": p["id"], "model_name": "dup", "capability": "TEXT_EMBEDDING"}, headers=h).json()["data"]
    # m2 改成 LLM 会与 m1 冲突
    assert client.patch(f"/api/v1/models/{m2['id']}", json={"capability": "LLM"}, headers=h).status_code == 409
    # 改成 RERANK 则不冲突
    assert client.patch(f"/api/v1/models/{m2['id']}", json={"capability": "RERANK"}, headers=h).status_code == 200
    assert m1["id"] != m2["id"]


def test_a2_partial_batch_leaves_no_orphan_files(client, seeded_admin, tmp_path, monkeypatch):
    """A2: [good.txt, bad.exe] -> 400 and no txt file left on disk."""
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    files = [
        ("files", ("good.txt", io.BytesIO("正常内容".encode()), "text/plain")),
        ("files", ("bad.exe", io.BytesIO(b"binary"), "application/octet-stream")),
    ]
    r = client.post(f"{KB}/{kb_id}/documents", files=files, headers=h)
    assert r.status_code == 400
    kb_dir = tmp_path / "uploads" / kb_id
    leftovers = list(kb_dir.glob("*")) if kb_dir.exists() else []
    assert leftovers == [], f"残留文件: {leftovers}"


def test_b2_discover_guesses_capability(client, seeded_admin, monkeypatch):
    """B2: bge-m3 -> TEXT_EMBEDDING, qwen -> LLM."""
    from app.api.v1 import models as models_api

    async def fake_discover(base_url, api_key=None):
        return [{"model_name": "qwen3-8b"}, {"model_name": "bge-m3"}, {"model_name": "bge-rerank-v2"}]

    monkeypatch.setattr(models_api, "discover_models", fake_discover)
    h = _login(client, seeded_admin)
    p = client.post(MODELS, json={"name": "Guess", "base_url": "http://127.0.0.1:1/v1"}, headers=h).json()["data"]
    assert client.post("/api/v1/models/discover", json={"provider_id": p["id"]}, headers=h).status_code == 200
    models = {m["model_name"]: m["capability"] for m in client.get("/api/v1/models", headers=h).json()["data"] if m["provider_id"] == p["id"]}
    assert models["qwen3-8b"] == "LLM"
    assert models["bge-m3"] == "TEXT_EMBEDDING"
    assert models["bge-rerank-v2"] == "RERANK"


def test_upload_rejects_mismatched_magic(client, seeded_admin):
    """C1：扩展名与魔数不符的伪装文件必须被拒绝。"""
    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h)
    # 内容是纯文本却伪装成 docx。
    r = client.post(
        f"{KB}/{kb_id}/documents",
        files={"files": ("fake.docx", b"this is plain text", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=h,
    )
    assert r.status_code == 400
    assert "内容与扩展名不符" in r.json()["message"]


def test_kb_rejects_large_overlap(client, seeded_admin):
    """P1-2：overlap 超过一半被 API 层拒绝。"""
    h = _login(client, seeded_admin)
    r = client.post(KB, json={"name": "大重叠", "chunk_size": 500, "chunk_overlap": 499}, headers=h)
    assert r.status_code == 422


def test_retrieval_rejects_stale_index(client, seeded_admin):
    """R3：索引模型/维度与当前配置不一致时明确拒绝，不返回语义不可比的结果。"""
    from app.core.config import settings
    from app.models import KnowledgeBase
    from sqlalchemy import select

    h = _login(client, seeded_admin)
    kb_id = _create_kb(client, h, "过期索引库")
    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        kb = db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id)).scalar_one()
        assert kb.embedding_model == settings.embedding_model_name
        kb.embedding_model = "fake-old-model"
        db.commit()
    finally:
        db.close()

    r = client.post("/api/v1/retrieval/search", json={
        "kb_id": kb_id, "query": "任意问题", "top_k": 4,
    }, headers=h)
    assert r.status_code == 409
    assert "索引已过期" in r.json()["message"]
    assert "重建" in r.json()["message"]
