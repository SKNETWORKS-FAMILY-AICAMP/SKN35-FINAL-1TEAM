"""감사 로그 화면 문구와 문구 검색 조건.

화면 문구(service.to_item)는 저장하지 않고 조회할 때 만든다. 그래서 검색어가 화면에 보이는
문구와 맞으면, 그 문구가 붙는 기록의 조건(행위·승인 방식)으로 바꿔 찾는다.
"""

from sqlalchemy import ColumnElement, and_, literal

from app.audit.models import AuditLog
from app.core.enums import ApprovalMode, AuditAction, AuditChannel
from app.projects.models import ProjectMemberRole

ACTION_LABEL = {
    AuditAction.VIEW: "열람",
    AuditAction.DOWNLOAD: "다운로드",
    AuditAction.UPLOAD: "업로드",
    AuditAction.APPROVE: "승인",
    AuditAction.REJECT: "반려",
    AuditAction.DELETE: "삭제",
}
UPLOAD_MODE_TEXT = {
    ApprovalMode.SELF.value: "자기 승인으로 바로 반영",
    ApprovalMode.SKIP.value: "승인 생략 문서라 바로 반영",
    ApprovalMode.MINOR.value: "경미한 변경으로 자동 반영",
}
NEW_DOCUMENT_TEXT = "새 문서"
SELF_FLAG = "자기 승인"
SELF_TEXT = "본인 제출 문서"
SKIP_TEXT = "승인 생략 문서"
OVERWRITE_FLAG = "승인 없는 덮어쓰기"
DELETE_TEXT = "권한으로 논리 삭제"
RETENTION_TEXT = "원본 파일 30일 보존 후 영구 삭제 대상"


def displayed_text_conditions(keyword: str) -> list[ColumnElement[bool]]:
    """검색어가 들어 있는 화면 문구마다 그 문구가 붙는 기록의 조건을 만든다."""
    action = AuditLog.action
    mode = AuditLog.detail["approval_mode"].as_string()

    def stored(key: str) -> ColumnElement[str]:
        return AuditLog.detail[key].as_string()

    self_approved = and_(action == AuditAction.APPROVE, mode == ApprovalMode.SELF.value)
    skipped = and_(action == AuditAction.APPROVE, mode == ApprovalMode.SKIP.value)
    overwrite = and_(skipped, AuditLog.detail["overwrite_count"].as_integer() > 0)
    uploaded = action == AuditAction.UPLOAD
    deleted = action == AuditAction.DELETE

    # 고정 문구: 검색어가 문구 안에 있을 때만 조건이 된다
    fixed: list[tuple[str, ColumnElement[bool]]] = [
        *((label, action == value) for value, label in ACTION_LABEL.items()),
        *((text, and_(uploaded, mode == value)) for value, text in UPLOAD_MODE_TEXT.items()),
        (SELF_FLAG, self_approved),
        (SELF_TEXT, self_approved),
        (SKIP_TEXT, skipped),
        (OVERWRITE_FLAG, overwrite),
        *(
            (f"{role.value} {DELETE_TEXT}", and_(deleted, AuditLog.actor_role == role))
            for role in ProjectMemberRole
        ),
        (RETENTION_TEXT, deleted),
        *(
            (channel.value, AuditLog.channel == channel)
            for channel in AuditChannel
            if channel != AuditChannel.WEB
        ),
    ]
    needle = keyword.lower()
    conditions = [condition for text, condition in fixed if needle in text.lower()]

    # 저장된 값이 섞인 문구: 같은 모양으로 이어 붙여 찾는다 (값이 없으면 NULL이라 걸리지 않는다)
    pattern = f"%{keyword}%"
    composed: list[tuple[ColumnElement[bool], ColumnElement[str]]] = [
        (
            action.in_(
                [AuditAction.VIEW, AuditAction.DOWNLOAD, AuditAction.APPROVE, AuditAction.DELETE]
            ),
            AuditLog.target_name + literal(" v") + stored("version_number"),
        ),
        (
            uploaded,
            AuditLog.target_name + literal(" (v") + stored("base_version_number") + literal(" 기준)"),
        ),
        (
            and_(uploaded, stored("base_version_number").is_(None)),
            AuditLog.target_name + literal(f" ({NEW_DOCUMENT_TEXT})"),
        ),
        (uploaded, literal("승인권자 ") + stored("approver_name") + literal(" 지정")),
        (action == AuditAction.REJECT, literal("사유: ") + stored("reject_reason")),
        (
            overwrite,
            literal("덮어쓰기 경고(사라진 문단 ")
            + stored("overwrite_count")
            + literal("곳)를 확인하고 반영"),
        ),
    ]
    conditions += [and_(condition, text.ilike(pattern)) for condition, text in composed]
    return conditions
