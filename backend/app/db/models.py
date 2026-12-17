# Alembic이 전체 테이블을 인식하도록 모든 도메인 models를 여기서 import
from app.audit.models import AuditLog  # noqa: F401
from app.documents.models import (  # noqa: F401
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.mcp_auth.models import MCPAuth, MCPOAuthClient  # noqa: F401
from app.notifications.models import Notification  # noqa: F401
from app.organizations.models import Company, Department, User  # noqa: F401
from app.projects.models import (  # noqa: F401
    Project,
    ProjectInvitation,
    ProjectMember,
    ProjectTeam,
)
