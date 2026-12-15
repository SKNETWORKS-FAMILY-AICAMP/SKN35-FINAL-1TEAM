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
