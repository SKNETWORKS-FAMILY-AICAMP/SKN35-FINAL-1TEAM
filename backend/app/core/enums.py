import enum


class YN(str, enum.Enum):
    Y = "Y"
    N = "N"


class NotificationType(str, enum.Enum):
    APPROVAL_REQUEST = "APPROVAL_REQUEST"
    APPROVAL_RESULT = "APPROVAL_RESULT"
    DOCUMENT_CHANGE = "DOCUMENT_CHANGE"

class UserLevel(str, enum.Enum):
    LIMITED = "LIMITED"
    MANAGER = "MANAGER"
    ADMIN = "ADMIN"

class ApprovalStatus(str, enum.Enum):
    APPROVED = "APPROVED"
    PENDING = "PENDING"
    REJECTED = "REJECTED"
    CANCELED = "CANCELED"


class AnalysisStatus(str, enum.Enum):
    """분석 기록 result.status (PENDING → RUNNING → COMPLETED/FAILED). 백엔드·워커가 함께 쓴다"""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ApprovalMode(str, enum.Enum):
    SKIP = "SKIP"
    SELF = "SELF"
    NORMAL = "NORMAL"
    MINOR = "MINOR"     # 경미한 변경 자동 반영 (승인·영향 팀 알림 없음, 기록에 '자동 반영(경미)')


class ProjectMemberRole(str, enum.Enum):
    PM = "PM"
    PL = "PL"
    MEMBER = "MEMBER"

class DocumentGrade(str, enum.Enum):
    COMPANY_PUBLIC = "COMPANY_PUBLIC"
    PROJECT_PRIVATE = "PROJECT_PRIVATE"
    TEAM_PRIVATE = "TEAM_PRIVATE"
    EXTERNAL_SHARED = "EXTERNAL_SHARED"

class VerificationPurpose(str, enum.Enum):
    COMPANY_REGISTER = "COMPANY_REGISTER"
    EMPLOYEE_SIGNUP = "EMPLOYEE_SIGNUP"
