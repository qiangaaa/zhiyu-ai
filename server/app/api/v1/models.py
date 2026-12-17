"""模型供应商与模型目录端点。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.adapters.openai_compatible import discover_models
from app.core.cache import get_redis
from app.core.database import get_db
from app.core.deps import get_current_admin, get_current_user
from app.core.responses import BizError, ok
from app.core.model_params import (
    guess_supports_thinking,
    split_model_meta,
    supports_thinking,
    supports_vision,
)
from app.core.secrets import decrypt_secret, encrypt_secret
from app.core.ssrf import validate_internal_model_url
from app.models import Model, ModelProvider, User
from app.schemas.model import (
    DiscoverRequest,
    ModelCreate,
    ModelOut,
    ModelPatch,
    ProviderCreate,
    ProviderOut,
    ProviderPatch,
)

router = APIRouter(tags=["model"])


def _guess_capability(model_name: str) -> str:
    """按模型名猜测能力，避免嵌入模型混入 LLM 下拉框。"""
    n = model_name.lower()
    if "rerank" in n:
        return "RERANK"
    if any(k in n for k in ("embed", "bge", "gte", "e5-", "text-embedding")):
        return "TEXT_EMBEDDING"
    return "LLM"


def _model_out(model: Model) -> dict:
    """构造模型视图，并派生 supports_thinking 供前端渲染深度思考开关。"""
    data = ModelOut.model_validate(model).model_dump(mode="json")
    data["supports_thinking"] = supports_thinking(model.params, model.model_name)
    data["supports_vision"] = supports_vision(model.params, model.model_name)
    return data


@router.get("/model-providers")
def list_providers(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    """列出模型供应商。"""
    rows = db.execute(select(ModelProvider).order_by(ModelProvider.created_at.desc())).scalars().all()
    return ok([ProviderOut.model_validate(p).model_dump(mode="json") for p in rows])


@router.post("/model-providers")
def create_provider(
    payload: ProviderCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """创建供应商并加密保存 API Key。"""
    base_url = validate_internal_model_url(payload.base_url)
    exists = db.execute(select(ModelProvider.id).where(ModelProvider.name == payload.name)).scalar_one_or_none()
    if exists:
        raise BizError(409, "供应商名称已存在")
    provider = ModelProvider(
        name=payload.name,
        base_url=base_url.rstrip("/"),
        api_key_encrypted=encrypt_secret(payload.api_key),
    )
    db.add(provider)
    db.commit()
    db.refresh(provider)
    return ok(ProviderOut.model_validate(provider).model_dump(mode="json"))


@router.patch("/model-providers/{provider_id}")
def update_provider(
    provider_id: str,
    payload: ProviderPatch,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """修改供应商配置。"""
    provider = db.get(ModelProvider, provider_id)
    if provider is None:
        raise BizError(404, "供应商不存在")
    data = payload.model_dump(exclude_unset=True)
    if "base_url" in data and data["base_url"]:
        data["base_url"] = validate_internal_model_url(data["base_url"]).rstrip("/")
    api_key = data.pop("api_key", None)
    if api_key is not None:
        provider.api_key_encrypted = encrypt_secret(api_key)
    for field, value in data.items():
        setattr(provider, field, value)
    db.commit()
    db.refresh(provider)
    return ok(ProviderOut.model_validate(provider).model_dump(mode="json"))


@router.delete("/model-providers/{provider_id}")
def delete_provider(
    provider_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """删除供应商及其关联模型。"""
    provider = db.get(ModelProvider, provider_id)
    if provider is None:
        raise BizError(404, "供应商不存在")
    # 显式清理：各方言的外键级联行为不一致。
    db.query(Model).filter_by(provider_id=provider_id).delete()
    db.delete(provider)
    db.commit()
    return ok(None, "供应商已删除")


@router.post("/model-providers/{provider_id}/health")
async def provider_health(
    provider_id: str,
    db: Session = Depends(get_db),
    redis=Depends(get_redis),
    _admin: User = Depends(get_current_admin),
):
    provider = db.get(ModelProvider, provider_id)
    if provider is None:
        raise BizError(404, "供应商不存在")
    # 30 秒去重：防止该端点成为内网探测放大器。
    dedupe_key = f"model:health:{provider_id}"
    if not redis.set(dedupe_key, "1", nx=True, ex=30):
        raise BizError(429, "健康检查过于频繁，请 30 秒后再试")
    try:
        await discover_models(provider.base_url, decrypt_secret(provider.api_key_encrypted))
        return ok({"healthy": True})
    except Exception as exc:
        return ok({"healthy": False, "error": str(exc)[:200]})


@router.get("/models")
def list_models(
    capability: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """列出模型，可按能力过滤。"""
    query = select(Model)
    if capability:
        query = query.where(Model.capability == capability)
    rows = db.execute(query.order_by(Model.created_at.desc())).scalars().all()
    return ok([_model_out(m) for m in rows])


@router.post("/models/discover")
async def discover(
    body: DiscoverRequest,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """从 OpenAI 兼容接口发现模型并登记。"""
    provider_id = body.provider_id
    provider = db.get(ModelProvider, provider_id)
    if provider is None:
        raise BizError(404, "供应商不存在")
    try:
        found = await discover_models(provider.base_url, decrypt_secret(provider.api_key_encrypted))
    except Exception as exc:
        raise BizError(502, f"拉取模型失败：{str(exc)[:200]}") from exc

    created = 0
    for item in found:
        model_name = item["model_name"]
        capability = _guess_capability(model_name)
        exists = db.execute(
            select(Model.id).where(
                Model.provider_id == provider_id,
                Model.model_name == model_name,
                Model.capability == capability,
            )
        ).scalar_one_or_none()
        if exists is None:
            db.add(Model(
                provider_id=provider_id,
                model_name=model_name,
                capability=capability,
                display_name=model_name,
                # P3：按名称猜测深度思考能力，管理员可在编辑页纠正。
                params={"supports_thinking": guess_supports_thinking(model_name)},
            ))
            created += 1
    db.commit()
    return ok({"found": len(found), "created": created})


@router.post("/models")
def create_model(
    body: ModelCreate,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """手工登记模型，作为发现失败时的兜底。"""
    provider_id = body.provider_id
    model_name = body.model_name
    if db.get(ModelProvider, provider_id) is None:
        raise BizError(404, "供应商不存在")
    exists = db.execute(
        select(Model.id).where(
            Model.provider_id == provider_id,
            Model.model_name == model_name,
            Model.capability == body.capability,
        )
    ).scalar_one_or_none()
    if exists:
        raise BizError(409, "模型已存在")
    model = Model(
        provider_id=provider_id,
        model_name=model_name,
        capability=body.capability,
        display_name=body.display_name or model_name,
        enabled=body.enabled,
        params={"supports_thinking": guess_supports_thinking(model_name)},
    )
    db.add(model)
    db.commit()
    db.refresh(model)
    return ok(_model_out(model))


@router.patch("/models/{model_id}")
def update_model(
    model_id: str,
    payload: ModelPatch,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """修改模型配置，能力冲突返回 409。"""
    model = db.get(Model, model_id)
    if model is None:
        raise BizError(404, "模型不存在")
    data = payload.model_dump(exclude_unset=True)

    # P3：supports_thinking 不是列，落在 params 元数据里。
    # 只改 params 时保留既有元数据，只改开关时保留既有工作室参数。
    thinking = data.pop("supports_thinking", None)
    if thinking is not None or "params" in data:
        existing_studio, existing_meta = split_model_meta(model.params)
        if "params" in data:
            studio, new_meta = split_model_meta(data["params"])
            meta = {**existing_meta, **new_meta}
        else:
            studio, meta = existing_studio, existing_meta
        if thinking is not None:
            meta["supports_thinking"] = bool(thinking)
            meta["supports_thinking_manual"] = True
        elif "params" in data and isinstance(data["params"], dict) and "supports_thinking" in data["params"]:
            meta["supports_thinking_manual"] = True
        data["params"] = {**studio, **meta}

    # (provider_id, model_name, capability) 唯一；提交前预检查，
    # 让能力冲突返回 409 而非 500。
    new_cap = data.get("capability")
    if new_cap and new_cap != model.capability:
        dup = db.execute(
            select(Model.id).where(
                Model.provider_id == model.provider_id,
                Model.model_name == model.model_name,
                Model.capability == new_cap,
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise BizError(409, "同一供应商下已存在同名同能力的模型")

    for field, value in data.items():
        setattr(model, field, value)
    try:
        db.commit()
    except IntegrityError as exc:  # 兜底：并发写入冲突
        db.rollback()
        raise BizError(409, "同一供应商下已存在同名同能力的模型") from exc
    db.refresh(model)
    return ok(_model_out(model))


@router.delete("/models/{model_id}")
def delete_model(
    model_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    """删除模型。"""
    model = db.get(Model, model_id)
    if model is None:
        raise BizError(404, "模型不存在")
    db.delete(model)
    db.commit()
    return ok(None, "模型已删除")
