from fastapi import APIRouter

from app.api.v1 import (
    admin,
    assistants,
    attachments,
    collab,
    auth,
    general,
    general_admin,
    kb,
    models,
    notifications,
    placeholders,
    retrieval,
    sessions,
    stats,
    system_notices,
    user,
)


api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(user.router)
api_router.include_router(admin.router)
api_router.include_router(stats.router)
api_router.include_router(models.router)
api_router.include_router(kb.router)
api_router.include_router(retrieval.router)
api_router.include_router(assistants.router)
api_router.include_router(sessions.router)
api_router.include_router(attachments.router)
api_router.include_router(general.router)
api_router.include_router(general_admin.router)
api_router.include_router(notifications.router)
api_router.include_router(collab.router)
api_router.include_router(system_notices.router)
api_router.include_router(system_notices.admin_router)
api_router.include_router(placeholders.router)
