"""知识库与文档管理端点。"""
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.responses import BizError, ok
from app.models import Document, KnowledgeBase, TaskRecord, User
from app.models.base import new_id
from app.schemas.kb import (
    DocumentOut,
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBasePatch,
    TaskOut,
    UploadResult,
)
from app.services import document_service

router = APIRouter(tags=["knowledge-base"])

ALLOWED_EXT = {
    ".pdf", ".docx", ".md", ".txt",  # 文档
    ".xlsx", ".xls", ".csv",          # 表格
    ".pptx",                          # 演示文稿
    ".html", ".htm",                  # 网页
    ".wps", ".et", ".dps",            # WPS 文字/表格/演示
}
MAX_FILE_BYTES = 20 * 1024 * 1024

# C1：扩展名 + 魔数双重校验。zip 系（docx/xlsx/pptx）以 PK 开头，
# PDF 以 %PDF 开头，OLE2（老 xls/wps）以 D0CF11E0 开头；纯文本/MD/CSV/HTML 放行。
_OLE2 = bytes.fromhex("d0cf11e0a1b11ae1")
_MAGIC_BINARY: dict[str, tuple[bytes, ...]] = {
    ".pdf": (b"%PDF",),
    ".docx": (b"PK",),
    ".xlsx": (b"PK",),
    ".pptx": (b"PK",),
    # WPS 新版是 OOXML（PK），老版是 OLE2；两种都接受，解析层再细分。
    ".wps": (b"PK", _OLE2),
    ".et": (b"PK", _OLE2),
    ".dps": (b"PK", _OLE2),
    ".xls": (_OLE2,),
}


def _check_magic(ext: str, content: bytes, filename: str) -> None:
    """二进制格式按魔数校验，防止改名绕过扩展名白名单。"""
    accepted = _MAGIC_BINARY.get(ext)
    if accepted is None:
        return  # 文本类格式（md/txt/csv/html）无需魔数
    if any(content.startswith(magic) for magic in accepted):
        return
    raise BizError(400, f"文件内容与扩展名不符：{filename}（疑似伪装文件）")


def _upload_root() -> Path:
    """返回上传根目录，路径相对工程而非 C 盘绝对路径。"""
    return Path(settings.upload_dir).resolve()


def _safe_path(storage_key: str) -> Path:
    """解析相对存储键并拒绝路径穿越。"""
    root = _upload_root()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root):
        raise BizError(400, "文件路径不合法")
    return candidate


def _kb_out(kb: KnowledgeBase) -> dict:
    return KnowledgeBaseOut.model_validate(kb).model_dump(mode="json")


def _get_kb(db: Session, kb_id: str, user: User) -> KnowledgeBase:
    """按 ID 查询知识库并校验归属。"""
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise BizError(404, "知识库不存在")
    if kb.owner_id != user.id:
        raise BizError(404, "知识库不存在")
    return kb


@router.get("/knowledge-bases")
def list_kbs(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """列出当前用户的知识库。"""
    rows = db.execute(
        select(KnowledgeBase).where(KnowledgeBase.owner_id == user.id).order_by(KnowledgeBase.created_at.desc())
    ).scalars().all()
    return ok([_kb_out(kb) for kb in rows])


@router.post("/knowledge-bases")
def create_kb(
    payload: KnowledgeBaseCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """创建知识库并快照当前嵌入模型配置。"""
    if payload.chunk_overlap > payload.chunk_size // 2:
        raise BizError(400, "重叠长度不能超过切片长度的一半（避免切片数爆炸）")
    kb = KnowledgeBase(
        id=new_id(),
        owner_id=user.id,
        name=payload.name,
        description=payload.description,
        chunk_size=payload.chunk_size,
        chunk_overlap=payload.chunk_overlap,
        embedding_model=settings.embedding_model_name,
        embedding_dim=settings.embedding_dim,
    )
    db.add(kb)
    db.commit()
    db.refresh(kb)
    return ok(_kb_out(kb))


@router.get("/knowledge-bases/{kb_id}")
def get_kb(kb_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return ok(_kb_out(_get_kb(db, kb_id, user)))


@router.patch("/knowledge-bases/{kb_id}")
def update_kb(
    kb_id: str,
    payload: KnowledgeBasePatch,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """修改知识库名称、描述或切片配置。"""
    kb = _get_kb(db, kb_id, user)
    data = payload.model_dump(exclude_unset=True)
    size = data.get("chunk_size", kb.chunk_size)
    overlap = data.get("chunk_overlap", kb.chunk_overlap)
    if overlap > size // 2:
        raise BizError(400, "重叠长度不能超过切片长度的一半（避免切片数爆炸）")
    for field, value in data.items():
        setattr(kb, field, value)
    db.commit()
    db.refresh(kb)
    return ok(_kb_out(kb))


@router.delete("/knowledge-bases/{kb_id}")
def delete_kb(kb_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """删除知识库，事务提交后清理磁盘目录。"""
    kb = _get_kb(db, kb_id, user)
    paths = document_service.delete_knowledge_base(db, kb)
    db.commit()
    document_service.invalidate_kb_caches(kb_id)
    # B3：仅在数据库提交成功后清理文件与目录。
    for storage_key in paths:
        path = _safe_path(storage_key)
        if path.exists():
            path.unlink()
    kb_dir = _upload_root() / kb_id
    if kb_dir.exists():
        shutil.rmtree(kb_dir)
    return ok(None, "知识库已删除")


@router.get("/knowledge-bases/{kb_id}/documents")
def list_documents(kb_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """列出知识库下的文档。"""
    _get_kb(db, kb_id, user)
    rows = db.execute(
        select(Document).where(Document.kb_id == kb_id).order_by(Document.created_at.desc())
    ).scalars().all()
    return ok([DocumentOut.model_validate(d).model_dump(mode="json") for d in rows])


async def ingest_documents(
    db: Session, kb_id: str, files: list[UploadFile], *, user_id: str
) -> list[dict]:
    """两阶段上传 + 建索引，供普通 KB 与内部 KB 共用（归属校验由调用方做）。

    user_id 只用于 TaskRecord 归属：内部 KB 写系统账号，不发通知。
    """
    # 第一阶段：先校验全部文件再动磁盘，避免批次中
    # 有坏文件时回滚后留下孤儿文件。
    validated: list[tuple[UploadFile, str, str, bytes]] = []
    for upload in files:
        filename = Path(upload.filename or "").name
        ext = Path(filename).suffix.lower()
        if ext == ".doc":
            raise BizError(400, "不支持旧版 .doc，请另存为 .docx")
        if ext not in ALLOWED_EXT:
            raise BizError(400, f"不支持的文件类型：{ext or '无扩展名'}")
        content = await upload.read()
        if len(content) > MAX_FILE_BYTES:
            raise BizError(400, f"文件过大：{filename}（上限 20MB）")
        if not content:
            raise BizError(400, f"文件为空：{filename}")
        _check_magic(ext, content, filename)
        validated.append((upload, filename, ext, content))

    # 第二阶段：写盘并建记录；出错时清理已写文件。
    upload_dir = _upload_root() / kb_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    tasks: list[tuple[str, str]] = []
    written: list[Path] = []
    try:
        for upload, filename, ext, content in validated:
            doc_id = new_id()
            storage_key = f"{kb_id}/{doc_id}{ext}"
            path = _safe_path(storage_key)
            path.write_bytes(content)
            written.append(path)
            doc = Document(
                id=doc_id, kb_id=kb_id, filename=filename, storage_path=storage_key,
                size=len(content), mime_type=upload.content_type, status="uploading",
            )
            task = TaskRecord(id=new_id(), user_id=user_id, doc_id=doc_id, type="document_index", status="pending")
            db.add(doc)
            db.add(task)
            db.flush()
            results.append(UploadResult(document_id=doc_id, task_id=task.id, filename=filename).model_dump())
            tasks.append((doc_id, task.id))
        db.commit()
    except Exception:
        db.rollback()
        for path in written:
            path.unlink(missing_ok=True)
        raise

    # P1：同步解析，无需 Celery worker。任务记录仍
    # 向前端暴露进度与状态；Celery 入队是 P4 的事。
    for doc_id, task_id in tasks:
        await document_service.process_document(db, doc_id, task_id)
    return results


@router.post("/knowledge-bases/{kb_id}/documents")
async def upload_documents(
    kb_id: str,
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """两阶段上传：先全量校验再落盘，异常时清理已写文件。"""
    _get_kb(db, kb_id, user)  # 归属校验
    return ok(await ingest_documents(db, kb_id, files, user_id=user.id))


@router.get("/documents/{doc_id}")
def get_document(doc_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """查询单个文档状态。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise BizError(404, "文档不存在")
    _get_kb(db, doc.kb_id, user)
    return ok(DocumentOut.model_validate(doc).model_dump(mode="json"))


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """删除文档及其切片与向量缓存。"""
    doc = db.get(Document, doc_id)
    if doc is None:
        raise BizError(404, "文档不存在")
    _get_kb(db, doc.kb_id, user)
    path = _safe_path(doc.storage_path)
    document_service.delete_document(db, doc)
    db.commit()
    document_service.invalidate_kb_caches(doc.kb_id)
    if path.exists():
        path.unlink()
    return ok(None, "文档已删除")


@router.post("/documents/{doc_id}/reindex")
async def reindex_document(
    doc_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise BizError(404, "文档不存在")
    _get_kb(db, doc.kb_id, user)
    task = TaskRecord(id=new_id(), user_id=user.id, doc_id=doc_id, type="document_reindex", status="pending")
    db.add(task)
    db.commit()
    await document_service.process_document(db, doc_id, task.id)
    return ok({"task_id": task.id})


@router.get("/tasks/{task_id}")
def get_task(task_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    task = db.get(TaskRecord, task_id)
    if task is None or task.user_id != user.id:
        raise BizError(404, "任务不存在")
    return ok(TaskOut.model_validate(task).model_dump(mode="json"))
