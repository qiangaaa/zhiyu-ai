"""W2：内部知识管理端点仅 admin 可用，KB owner 强制系统账号。"""
from app.core.database import get_db
from app.models import KnowledgeBase, User

SYSTEM_ID = "00000000-0000-0000-0000-000000000001"
SYSTEM_NAME = "__system_general_kb__"
ADMIN = "/api/v1/general/admin"


def _headers(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['access_token']}"}


def _ensure_system(db):
    if db.get(User, SYSTEM_ID) is None:
        db.add(User(
            id=SYSTEM_ID, username=SYSTEM_NAME, display_name="系统内部知识库",
            password_hash="!disabled!", role="system", status="disabled",
        ))
        db.commit()


def _session(client):
    gen = client.app.dependency_overrides[get_db]()
    return gen, next(gen)


def test_non_admin_cannot_touch_internal_kb(client, seeded_admin):
    """普通用户的任何管理请求都是 403，swagger 里也只有 admin 能调用。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    # 管理员建一个普通用户，避免依赖邀请码开关。
    admin_h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    created = client.post("/api/v1/admin/users", headers=admin_h, json={
        "username": "general_kb_member", "display_name": "普通用户",
        "password": "Good@12345", "role": "member", "status": "active",
    })
    assert created.status_code == 200, created.text
    h = _headers(client, "general_kb_member", "Good@12345")
    for method, path in (
        ("GET", f"{ADMIN}/categories"),
        ("POST", f"{ADMIN}/categories"),
        ("GET", f"{ADMIN}/categories/x/documents"),
        ("DELETE", f"{ADMIN}/documents/x"),
    ):
        r = client.request(method, path, headers=h, json={} if method == "POST" else None)
        assert r.status_code == 403, (method, path, r.text)


def test_category_crud_and_rules_validation(client, seeded_admin):
    """分类动态可配；非法规则（超长/超条数）被拒。"""
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    created = client.post(f"{ADMIN}/categories", headers=h, json={
        "name": "单位制度", "description": "报销、考勤等制度",
        "route_rules": ["报销*", "考勤"], "priority": 9,
    })
    assert created.status_code == 200, created.text
    cid = created.json()["data"]["id"]
    assert created.json()["data"]["route_rules"] == ["报销*", "考勤"]

    bad = client.post(f"{ADMIN}/categories", headers=h, json={
        "name": "坏规则", "route_rules": ["x" * 201],
    })
    assert bad.status_code == 400
    bad_many = client.post(f"{ADMIN}/categories", headers=h, json={
        "name": "太多规则", "route_rules": [f"规则{i}" for i in range(51)],
    })
    assert bad_many.status_code == 400

    patched = client.patch(f"{ADMIN}/categories/{cid}", headers=h, json={
        "route_rules": ["差旅*"], "enabled": False,
    })
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["route_rules"] == ["差旅*"] and data["enabled"] is False

    deleted = client.delete(f"{ADMIN}/categories/{cid}", headers=h)
    assert deleted.status_code == 200
    assert client.get(f"{ADMIN}/categories", headers=h).json()["data"] == []


def test_internal_kb_owner_is_system_and_hidden_from_user(client, seeded_admin):
    """创建 KB 时 owner 强制系统账号；普通用户拿不到这个 KB。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "内部资料"}).json()["data"]
    created = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={
        "name": "单位内部库", "chunk_size": 300, "chunk_overlap": 30,
    })
    assert created.status_code == 200, created.text
    kb_id = created.json()["data"]["id"]

    gen, db = _session(client)
    try:
        kb = db.get(KnowledgeBase, kb_id)
        assert kb.owner_id == SYSTEM_ID
    finally:
        db.close()
        gen.close()

    hidden = client.get(f"/api/v1/knowledge-bases/{kb_id}", headers=h)
    assert hidden.status_code == 404


def test_orphan_internal_kb_list_and_cleanup(client, seeded_admin):
    """删除分类后保留的内部 KB 应出现在清理列表，并可被管理员显式删除。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "待删除分类"}).json()["data"]
    kb_id = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={
        "name": "保留的内部库",
    }).json()["data"]["id"]
    assert client.delete(f"{ADMIN}/categories/{category['id']}", headers=h).status_code == 200

    orphans = client.get(f"{ADMIN}/orphan-knowledge-bases", headers=h)
    assert orphans.status_code == 200
    assert any(item["id"] == kb_id and item["name"] == "保留的内部库" for item in orphans.json()["data"])

    cleaned = client.delete(f"{ADMIN}/orphan-knowledge-bases/{kb_id}", headers=h)
    assert cleaned.status_code == 200
    assert not any(item["id"] == kb_id for item in client.get(f"{ADMIN}/orphan-knowledge-bases", headers=h).json()["data"])
    assert client.delete(f"{ADMIN}/orphan-knowledge-bases/{kb_id}", headers=h).status_code == 404


def test_upload_and_delete_internal_document(client, seeded_admin):
    """上传走已签收流水线；文档不产生真人通知，删除清记录。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "制度"}).json()["data"]
    kb_id = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={
        "name": "制度库",
    }).json()["data"]["id"]
    uploaded = client.post(f"{ADMIN}/knowledge-bases/{kb_id}/documents", headers=h, files={
        "files": ("内部制度.md", "# 差旅制度\n住宿费实行限额报销。\n".encode("utf-8"), "text/markdown"),
    })
    assert uploaded.status_code == 200, uploaded.text
    doc_id = uploaded.json()["data"][0]["document_id"]

    listed = client.get(f"{ADMIN}/categories/{category['id']}/documents", headers=h)
    assert listed.status_code == 200
    assert any(d["id"] == doc_id and d["status"] == "ready" for d in listed.json()["data"])

    deleted = client.delete(f"{ADMIN}/documents/{doc_id}", headers=h)
    assert deleted.status_code == 200
    assert not any(d["id"] == doc_id for d in client.get(
        f"{ADMIN}/categories/{category['id']}/documents", headers=h
    ).json()["data"])


def test_duplicate_internal_kb_is_rejected(client, seeded_admin):
    """审查 P1-3：重复建库必须 409，不能覆盖分类映射产生孤儿 KB。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "防重复"}).json()["data"]
    first = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={"name": "库一"})
    assert first.status_code == 200
    second = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={"name": "库二"})
    assert second.status_code == 409


def test_category_name_byte_limit(client, seeded_admin):
    """达梦按字节计长：30 个汉字（90 字节）必须在入库前被拒。"""
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    r = client.post(f"{ADMIN}/categories", headers=h, json={"name": "单位内部制度" * 5})
    assert r.status_code == 422


def test_reindex_internal_document(client, seeded_admin):
    """审查 P1-1：解析失败/换配置后，管理员能原地重建内部文档。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "重建"}).json()["data"]
    kb_id = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h,
                        json={"name": "重建库"}).json()["data"]["id"]
    uploaded = client.post(f"{ADMIN}/knowledge-bases/{kb_id}/documents", headers=h, files={
        "files": ("制度.md", "# 制度\n按流程办理。\n".encode("utf-8"), "text/markdown"),
    })
    doc_id = uploaded.json()["data"][0]["document_id"]
    rebuilt = client.post(f"{ADMIN}/documents/{doc_id}/reindex", headers=h, json={})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["data"]["status"] == "ready"
    listed = client.get(f"{ADMIN}/categories/{category['id']}/documents", headers=h).json()["data"]
    assert next(d for d in listed if d["id"] == doc_id)["status"] == "ready"


def test_internal_kb_name_byte_limit(client, seeded_admin):
    """复审 R1：内部 KB 名称按字节校验，50 汉字（150 字节）应被拒。"""
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "库名字节"}).json()["data"]
    r = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h,
                    json={"name": "内部知识库" * 10})
    assert r.status_code == 422


def test_ordinary_kb_name_byte_limit(client, seeded_admin):
    """复审 R1：普通用户 KB 创建同样按字节校验（既有问题一并补）。"""
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    r = client.post("/api/v1/knowledge-bases", headers=h,
                    json={"name": "我的知识库" * 10})
    assert r.status_code == 422


def test_internal_kb_chunk_settings_read_and_patch(client, seeded_admin):
    """管理员可读取并修改内部知识库切片参数；非法重叠被拒；嵌入模型快照保持只读。"""
    gen, db = _session(client)
    try:
        _ensure_system(db)
    finally:
        db.close()
        gen.close()
    h = _headers(client, seeded_admin["username"], seeded_admin["password"])
    category = client.post(f"{ADMIN}/categories", headers=h, json={"name": "切片参数"}).json()["data"]
    created = client.post(f"{ADMIN}/categories/{category['id']}/knowledge-bases", headers=h, json={
        "name": "切片参数库", "chunk_size": 300, "chunk_overlap": 30,
    })
    assert created.status_code == 200, created.text
    kb_id = created.json()["data"]["id"]

    info = client.get(f"{ADMIN}/categories/{category['id']}/knowledge-base", headers=h)
    assert info.status_code == 200, info.text
    data = info.json()["data"]
    assert data["chunk_size"] == 300 and data["chunk_overlap"] == 30
    assert data["embedding_model"] and data["embedding_dim"] > 0

    bad = client.patch(f"{ADMIN}/knowledge-bases/{kb_id}", headers=h, json={
        "chunk_size": 500, "chunk_overlap": 400,
    })
    assert bad.status_code == 400
    patched = client.patch(f"{ADMIN}/knowledge-bases/{kb_id}", headers=h, json={
        "chunk_size": 800, "chunk_overlap": 100,
    })
    assert patched.status_code == 200, patched.text
    updated = patched.json()["data"]
    assert updated["chunk_size"] == 800 and updated["chunk_overlap"] == 100
    # 嵌入模型快照只读：修改切片参数不影响它。
    assert updated["embedding_model"] == data["embedding_model"]
    assert updated["embedding_dim"] == data["embedding_dim"]
