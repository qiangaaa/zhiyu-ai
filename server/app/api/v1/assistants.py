"""应用端点：CRUD、发布状态与知识库绑定（owner 私有）。"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.request_ip import client_ip
from app.core.database import get_db
from app.core.deps import get_current_user
from app.core.model_params import merge_studio_params
from app.core.responses import BizError, ok
from app.models import (
    Assistant,
    AssistantKbBinding,
    Conversation,
    KnowledgeBase,
    Model,
    User,
    Workspace,
)
from app.models.base import new_id
from app.schemas.assistant import AssistantCreate, AssistantOut, AssistantPatch
from app.services import audit_service

router = APIRouter(prefix="/assistants", tags=["assistant"])


def _client_ip(request: Request) -> str:
    """提取客户端 IP 用于审计。"""
    return client_ip(request)


def _workspace_id(db: Session, user: User) -> str:
    """取用户的默认工作区；注册时必有，缺失说明数据异常。"""
    wid = db.execute(
        select(Workspace.id).where(Workspace.owner_id == user.id).limit(1)
    ).scalar_one_or_none()
    if wid is None:
        raise BizError(409, "当前账号没有工作区，请联系管理员")
    return wid


def _get_owned(db: Session, assistant_id: str, user: User) -> Assistant:
    """按 ID 取应用并校验归属，跨用户一律 404。"""
    assistant = db.get(Assistant, assistant_id)
    if assistant is None or assistant.owner_id != user.id:
        raise BizError(404, "应用不存在")
    return assistant


def _kb_ids(db: Session, assistant_id: str) -> list[str]:
    """列出应用当前绑定的知识库 ID。"""
    return list(db.execute(
        select(AssistantKbBinding.kb_id).where(
            AssistantKbBinding.assistant_id == assistant_id
        )
    ).scalars().all())


def _set_kb_bindings(db: Session, assistant: Assistant, kb_ids: list[str]) -> None:
    """替换绑定关系；仅允许绑定 owner 自己的知识库。"""
    unique_ids = list(dict.fromkeys(kb_ids))
    if unique_ids:
        count = db.execute(
            select(func.count(KnowledgeBase.id)).where(
                KnowledgeBase.id.in_(unique_ids), KnowledgeBase.owner_id == assistant.owner_id
            )
        ).scalar_one()
        if count != len(unique_ids):
            raise BizError(404, "部分知识库不存在或不属于当前账号")
    db.execute(
        AssistantKbBinding.__table__.delete().where(
            AssistantKbBinding.assistant_id == assistant.id
        )
    )
    for kb_id in unique_ids:
        db.add(AssistantKbBinding(assistant_id=assistant.id, kb_id=kb_id))


def _out(db: Session, assistant: Assistant) -> dict:
    """构造应用详情；参数来源由服务端计算，避免客户端误判。"""
    model = db.get(Model, assistant.model_id) if assistant.model_id else None
    params = merge_studio_params(
        model.params if model else None,
        assistant.config.get("model_params") if assistant.config else None,
    )[1]
    data = AssistantOut.model_validate(assistant).model_dump(mode="json")
    data["kb_ids"] = _kb_ids(db, assistant.id)
    data["params_source"] = params
    return data


@router.get("")
def list_assistants(
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """列出我的应用；不分页（P2 数据量小）。"""
    stmt = select(Assistant).where(Assistant.owner_id == user.id)
    if status in ("draft", "published"):
        stmt = stmt.where(Assistant.status == status)
    rows = db.execute(stmt.order_by(Assistant.updated_at.desc())).scalars().all()
    return ok([_out(db, row) for row in rows])


@router.post("")
def create_assistant(
    payload: AssistantCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """创建应用（默认 draft），并保存知识库绑定。"""
    assistant = Assistant(
        id=new_id(),
        workspace_id=_workspace_id(db, user),
        owner_id=user.id,
        name=payload.name.strip(),
        description=payload.description,
        system_prompt=payload.system_prompt,
        variables=payload.variables,
        model_id=payload.model_id,
        status="draft",
        config=payload.config,
    )
    try:
        db.add(assistant)
        db.flush()
        _set_kb_bindings(db, assistant, payload.kb_ids)
        audit_service.record(
            db, actor=user, action="assistant.create", target_type="assistant",
            target_id=assistant.id, detail={"name": assistant.name}, ip=_client_ip(request),
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, "应用创建失败，请检查关联数据") from exc
    db.refresh(assistant)
    return ok(_out(db, assistant))


@router.get("/{assistant_id}")
def get_assistant(
    assistant_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """应用详情。"""
    return ok(_out(db, _get_owned(db, assistant_id, user)))


@router.patch("/{assistant_id}")
def update_assistant(
    assistant_id: str,
    payload: AssistantPatch,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """修改应用；只更新显式传入的字段。"""
    assistant = _get_owned(db, assistant_id, user)
    data = payload.model_dump(exclude_unset=True)
    kb_ids = data.pop("kb_ids", None)
    for field, value in data.items():
        setattr(assistant, field, value)
    try:
        if kb_ids is not None:
            _set_kb_bindings(db, assistant, kb_ids)
        audit_service.record(
            db, actor=user, action="assistant.update", target_type="assistant",
            target_id=assistant.id, detail={"fields": sorted(data)}, ip=_client_ip(request),
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BizError(409, "应用保存失败，请检查关联数据") from exc
    db.refresh(assistant)
    return ok(_out(db, assistant))


@router.post("/{assistant_id}/publish")
def publish_assistant(
    assistant_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """发布应用；未绑定模型时拒绝，避免开会话后无法调用。"""
    assistant = _get_owned(db, assistant_id, user)
    if assistant.model_id is None:
        raise BizError(400, "请先为应用选择模型后再发布")
    assistant.status = "published"
    audit_service.record(
        db, actor=user, action="assistant.publish", target_type="assistant",
        target_id=assistant.id, ip=_client_ip(request),
    )
    db.commit()
    db.refresh(assistant)
    return ok(_out(db, assistant))


@router.post("/{assistant_id}/unpublish")
def unpublish_assistant(
    assistant_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """撤回为草稿；已有会话保留但不再接受新消息。"""
    assistant = _get_owned(db, assistant_id, user)
    assistant.status = "draft"
    audit_service.record(
        db, actor=user, action="assistant.unpublish", target_type="assistant",
        target_id=assistant.id, ip=_client_ip(request),
    )
    db.commit()
    db.refresh(assistant)
    return ok(_out(db, assistant))


@router.delete("/{assistant_id}")
def delete_assistant(
    assistant_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """删除应用；显式置空会话关联以保留历史（不依赖方言的级联行为）。"""
    assistant = _get_owned(db, assistant_id, user)
    audit_service.record(
        db, actor=user, action="assistant.delete", target_type="assistant",
        target_id=assistant.id, detail={"name": assistant.name}, ip=_client_ip(request),
    )
    # 显式置空，避免部分方言的 ON DELETE SET NULL 不生效或 identity map 缓存旧值。
    for conversation in db.execute(
        select(Conversation).where(Conversation.assistant_id == assistant.id)
    ).scalars().all():
        conversation.assistant_id = None
    db.delete(assistant)
    db.commit()
    return ok(None)
