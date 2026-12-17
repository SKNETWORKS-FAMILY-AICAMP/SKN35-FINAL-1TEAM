from datetime import datetime
from typing import Literal

from pydantic import BaseModel

AuditCategory = Literal["SUBMISSION", "ACCESS"]
AuditFlag = Literal["자기 승인", "승인 없는 덮어쓰기"]


class AuditLogItem(BaseModel):
    """감사 로그 화면 한 줄 (frontend api/governance.ts의 AuditLog와 같은 모양)"""

    id: str
    at: datetime
    actor: str
    category: AuditCategory
    action: str
    target: str
    detail: str
    flag: AuditFlag | None = None
    channel: str
    # AI 판정 수정 기록용 자리. 지금은 항상 null
    ai: None = None


DocumentAccessAction = Literal["VIEW", "DOWNLOAD"]


class DocumentAccessItem(BaseModel):
    """문서 이력 패널 한 줄: 그 문서의 열람·다운로드 기록 (frontend api/documents.ts의 DocumentAccessLog)"""

    id: str
    at: datetime
    actor: str
    action: DocumentAccessAction
    version_id: int | None
    version_number: int | None
    # 다운로드일 때만: "파일명 (크기 B)"
    file: str | None = None
    channel: str
