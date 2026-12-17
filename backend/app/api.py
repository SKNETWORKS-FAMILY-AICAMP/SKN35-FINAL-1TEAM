from fastapi import APIRouter

from app.assistant.router import router as assistant_router
from app.audit.router import document_router as audit_document_router
from app.audit.router import router as audit_router
from app.auth.router import router as auth_router
from app.documents.router import router as documents_router
from app.mcp_auth.router import router as mcp_auth_router
from app.notifications.router import router as notifications_router
from app.organizations.router import router as organizations_router
from app.organizations.router import users_router
from app.projects.router import invitations_router
from app.projects.router import router as projects_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth_router)
api_router.include_router(organizations_router)
api_router.include_router(users_router)
api_router.include_router(projects_router)
api_router.include_router(invitations_router)
api_router.include_router(documents_router)
api_router.include_router(notifications_router)
api_router.include_router(mcp_auth_router)
api_router.include_router(audit_router)
api_router.include_router(audit_document_router)
api_router.include_router(assistant_router)
