"""通用对话内的内部知识管理端点：全部仅 admin 可见可用。

普通用户的 /general/* 不含任何知识库 CRUD/列表/检索接口；内部 KB 的 owner
由后端强制写系统账号，前端不能指定。
"""
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.kb import _safe_path, _upload_root, ingest_documents
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_admin
from app.core.route_rules import validate_rules
from app.core.responses import BizError, ok
from app.models import Document, GeneralKbCategory, KnowledgeBase, TaskRecord, User
from app.models.base import new_id
from app.schemas.general_admin import (
    CategoryCreate,
    CategoryOut,
    CategoryPatch,
    InternalKbCreate,
    InternalKbPatch,
)
from app.services import document_service

router = APIRouter(prefix="/general/admin", tags=["general-admin"])

SYSTEM_USERNAME = "__system_general_kb__"


def _system_user_id(db: Session) -> str:
    """内部知识的 owner；迁移 0010 未执行时明确报错，不偷偷建用户。"""
    user_id = db.execute(
        select(User.id).where(User.username == SYSTEM_USERNAME)
    ).scalar_one_or_none()
    if user_id is None:
        raise BizError(500, "内部知识库系统账号缺失，请先执行数据库迁移")
    return user_id


def _list_categories(db: Session) -> list[GeneralKbCategory]:
    return list(db.execute(
        select(GeneralKbCategory).order_by(GeneralKbCategory.priority.desc(), GeneralKbCategory.created_at)
    ).scalars().all())


def _get_category(db: Session, category_id: str) -> GeneralKbCategory:
    category = db.get(GeneralKbCategory, category_id)
    if category is None:
        raise BizError(404, "分类不存在")
    return category


def _get_internal_kb(db: Session, kb_id: str | None) -> KnowledgeBase:
    if not kb_id:
        raise BizError(400, "该分类还没有知识库，请先创建")
    kb = db.get(KnowledgeBase, kb_id)
    system_id = _system_user_id(db)
    if kb is None or kb.owner_id != system_id:
        raise BizError(404, "内部知识库不存在")
    return kb


def _out(category: GeneralKbCategory) -> dict:
    return CategoryOut.model_validate(category).model_dump(mode="json")


def _kb_view(kb: KnowledgeBase) -> dict:
    """内部知识库的只读概览：切片参数、嵌入模型快照与统计。"""
    return {
        "id": kb.id,
        "name": kb.name,
        "description": kb.description or "",
        "chunk_size": kb.chunk_size,
        "chunk_overlap": kb.chunk_overlap,
        "embedding_model": kb.embedding_model,
        "embedding_dim": kb.embedding_dim,
        "doc_count": kb.doc_count,
        "size_bytes": kb.size_bytes,
    }


@router.get("/categories")
def list_categories(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)):
    """分类列表（含路由规则），按优先级降序。"""
    return ok([_out(c) for c in _list_categories(db)])


@router.post("/categories")
def create_category(
    payload: CategoryCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """新建分类；不预置分类，全部由管理员配置。"""
    try:
        rules = validate_rules(payload.route_rules)
    except ValueError as exc:
        raise BizError(400, str(exc)) from exc
    category = GeneralKbCategory(
        id=new_id(), name=payload.name.strip(), description=payload.description,
        route_rules=rules, kb_id=None, enabled=payload.enabled, priority=payload.priority,
    )
    db.add(category)
    db.commit()
    db.refresh(category)
    return ok(_out(category))


@router.patch("/categories/{category_id}")
def update_category(
    category_id: str,
    payload: CategoryPatch,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """改分类；规则变更后下一次提问立即生效（路由层不缓存规则）。"""
    category = _get_category(db, category_id)
    data = payload.model_dump(exclude_unset=True)
    if "route_rules" in data:
        try:
            data["route_rules"] = validate_rules(data["route_rules"])
        except ValueError as exc:
            raise BizError(400, str(exc)) from exc
    if "name" in data and data["name"] is not None:
        data["name"] = data["name"].strip()
    for key, value in data.items():
        if value is not None:
            setattr(category, key, value)
    db.commit()
    db.refresh(category)
    return ok(_out(category))


@router.delete("/categories/{category_id}")
def delete_category(
    category_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """只删分类映射，不删 KB 与文档（防误删资料）。"""
    category = _get_category(db, category_id)
    db.delete(category)
    db.commit()
    return ok(None, "分类已删除，知识库与文档已保留")


@router.get("/orphan-knowledge-bases")
def list_orphan_knowledge_bases(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """列出删分类后保留但已无分类入口的内部知识库，供管理员决定是否清理。"""
    system_id = _system_user_id(db)
    bound_ids = select(GeneralKbCategory.kb_id).where(GeneralKbCategory.kb_id.is_not(None))
    rows = db.execute(
        select(KnowledgeBase)
        .where(KnowledgeBase.owner_id == system_id, ~KnowledgeBase.id.in_(bound_ids))
        .order_by(KnowledgeBase.created_at.desc())
    ).scalars().all()
    return ok([
        {
            "id": kb.id,
            "name": kb.name,
            "doc_count": kb.doc_count,
            "size_bytes": kb.size_bytes,
            "created_at": kb.created_at.isoformat() if kb.created_at else None,
        }
        for kb in rows
    ])


@router.delete("/orphan-knowledge-bases/{kb_id}")
def delete_orphan_knowledge_base(
    kb_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """清理仍无分类关联的内部知识库及其文档/切片/文件；仍被分类引用时拒绝。"""
    kb = _get_internal_kb(db, kb_id)
    bound = db.execute(
        select(GeneralKbCategory.id).where(GeneralKbCategory.kb_id == kb_id)
    ).scalar_one_or_none()
    if bound is not None:
        raise BizError(409, "该内部知识库仍被分类使用，不能作为孤儿清理")
    paths = document_service.delete_knowledge_base(db, kb)
    db.commit()
    document_service.invalidate_kb_caches(kb_id)
    for storage_key in paths:
        _safe_path(storage_key).unlink(missing_ok=True)
    kb_dir = _upload_root() / kb_id
    if kb_dir.exists():
        shutil.rmtree(kb_dir)
    return ok(None, "未关联内部知识库已清理")


@router.post("/categories/{category_id}/knowledge-bases")
def create_internal_kb(
    category_id: str,
    payload: InternalKbCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """为分类建内部 KB；owner 强制系统账号，与当前登录管理员无关。"""
    category = _get_category(db, category_id)
    # 防止重复建库覆盖映射、把旧 KB 变成无人可达的孤儿。
    if category.kb_id:
        raise BizError(409, "该分类已有知识库，请直接使用或先删除旧库")
    if payload.chunk_overlap > payload.chunk_size // 2:
        raise BizError(400, "重叠长度不能超过切片长度的一半（避免切片数爆炸）")
    kb = KnowledgeBase(
        id=new_id(), owner_id=_system_user_id(db), name=payload.name.strip(),
        description=payload.description, chunk_size=payload.chunk_size,
        chunk_overlap=payload.chunk_overlap,
        embedding_model=settings.embedding_model_name, embedding_dim=settings.embedding_dim,
    )
    db.add(kb)
    db.flush()
    category.kb_id = kb.id
    db.commit()
    return ok({"id": kb.id, "name": kb.name, "category_id": category.id})


@router.get("/categories/{category_id}/knowledge-base")
def get_internal_kb(
    category_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """读取分类下内部知识库的当前切片参数与嵌入模型快照（供管理页展示/编辑）。"""
    category = _get_category(db, category_id)
    return ok(_kb_view(_get_internal_kb(db, category.kb_id)))


@router.patch("/knowledge-bases/{kb_id}")
def update_internal_kb(
    kb_id: str,
    payload: InternalKbPatch,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """修改内部知识库切片参数；仅对之后上传或重建索引的文档生效。

    与个人知识库保持同一约束：chunk_size 100–2000、chunk_overlap 0–500，
    且重叠长度不能超过切片长度的一半。嵌入模型快照只读，不在此处修改。
    """
    kb = _get_internal_kb(db, kb_id)
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise BizError(400, "没有需要修改的切片参数")
    size = data.get("chunk_size", kb.chunk_size)
    overlap = data.get("chunk_overlap", kb.chunk_overlap)
    if overlap > size // 2:
        raise BizError(400, "重叠长度不能超过切片长度的一半（避免切片数爆炸）")
    for field, value in data.items():
        setattr(kb, field, value)
    db.commit()
    db.refresh(kb)
    return ok(_kb_view(kb))


@router.get("/categories/{category_id}/documents")
def list_internal_documents(
    category_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """列出分类下内部文档（供管理页轮询状态）。"""
    category = _get_category(db, category_id)
    kb = _get_internal_kb(db, category.kb_id)
    rows = db.execute(
        select(Document).where(Document.kb_id == kb.id).order_by(Document.created_at.desc())
    ).scalars().all()
    # 与工作室文档列表同结构，前端可直接复用 KbDocument 类型。
    from app.schemas.kb import DocumentOut

    return ok([DocumentOut.model_validate(d).model_dump(mode="json") for d in rows])


@router.post("/knowledge-bases/{kb_id}/documents")
async def upload_internal_documents(
    kb_id: str,
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """上传内部文档，复用已签收的解析→切块→嵌入流水线。"""
    _get_internal_kb(db, kb_id)
    results = await ingest_documents(db, kb_id, files, user_id=_system_user_id(db))
    return ok(results)


@router.delete("/documents/{doc_id}")
def delete_internal_document(
    doc_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """删除内部文档及其切片/向量缓存与磁盘文件。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise BizError(404, "文档不存在")
    _get_internal_kb(db, doc.kb_id)
    path: Path = _safe_path(doc.storage_path)
    document_service.delete_document(db, doc)
    db.commit()
    document_service.invalidate_kb_caches(doc.kb_id)
    path.unlink(missing_ok=True)
    return ok(None, "文档已删除")


@router.post("/documents/{doc_id}/reindex")
async def reindex_internal_document(
    doc_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """按当前解析/切块配置重建内部文档索引（换模型或解析失败后用）。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise BizError(404, "文档不存在")
    _get_internal_kb(db, doc.kb_id)
    task = TaskRecord(
        id=new_id(), user_id=_system_user_id(db), doc_id=doc_id,
        type="document_reindex", status="pending",
    )
    db.add(task)
    db.commit()
    await document_service.process_document(db, doc_id, task.id)
    return ok({"task_id": task.id, "status": doc.status})


@router.get("/tasks/{task_id}")
def get_internal_task(
    task_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """内部文档任务状态；归属必须是系统账号，避免读到普通用户任务。"""
    task = db.get(TaskRecord, task_id)
    if task is None or task.user_id != _system_user_id(db):
        raise BizError(404, "任务不存在")
    return ok({"id": task.id, "status": task.status, "progress": task.progress,
               "error_msg": task.error_msg})
