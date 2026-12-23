"""챗봇 도구 전용 읽기 쿼리. 다른 도메인 repository에 없는 조회만 둔다 (쓰기 없음).

권한 규칙은 documents.repository.list_head_documents와 같다:
같은 회사·프로젝트, 삭제되지 않은 문서, '팀 내부' 문서는 같은 팀만.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

# passages가 tools.base를 가져오므로 이름이 아니라 모듈로 참조한다 (순환 가져오기 방지)
from app.assistant import passages as passage_rules
from app.core.enums import YN, ApprovalStatus, DocumentGrade, NotificationType
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.notifications.models import Notification
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectTeam


def _readable(team_id: int | None):
    """'팀 내부' 문서는 같은 팀만. 팀이 없는 사용자(PM 등)는 팀 내부 문서를 보지 않는다."""
    if team_id is None:
        return DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE
    return or_(
        DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
        DocumentVersion.project_team_id == team_id,
    )


async def list_unanswered_change_notifications(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, *, limit: int
):
    """내가 받고 아직 응답(작업 필요/작업 없음)하지 않은 변경 알림. 리마인드된 것이 위로 온다.

    (Notification, 문서 이름, 버전 번호) 목록과 전체 건수를 돌려준다.
    """
    me = (
        select(ProjectMember.project_member_id)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .where(
            ProjectMember.user_id == user.user_id,
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            Project.company_id == user.company_id,
        )
    )
    base = (
        select(Notification, DocumentVersion.name, DocumentVersion.version_number)
        .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(
            Notification.project_id == project_id,
            Notification.to_user_id.in_(me),
            Notification.type == NotificationType.DOCUMENT_CHANGE,
            Notification.response.is_(None),
            Document.is_deleted == YN.N,
            _readable(team_id),  # 알림을 받은 뒤 팀을 옮겼으면 옛 팀의 '팀 내부' 문서는 뺀다
        )
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await db.execute(
            base.order_by(
                func.coalesce(Notification.reminded_at, Notification.created_at).desc(),
                Notification.notification_id.desc(),
            ).limit(limit)
        )
    ).all()
    return rows, total or 0


async def list_unread_approval_notifications(
    db: AsyncSession, user: User, project_id: int, *,
    types: tuple[NotificationType, ...], exclude_approval_ids: list[int], limit: int,
):
    """내가 받고 아직 읽지 않은 승인 요청·승인 결과 알림 (화면의 미확인 알림에 함께 세는 것). 최근순.

    (Notification, DocumentApproval, DocumentVersion) 목록과 전체 건수를 돌려준다.
    """
    base = (
        select(Notification, DocumentApproval, DocumentVersion)
        .join(ProjectMember, ProjectMember.project_member_id == Notification.to_user_id)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(
            ProjectMember.user_id == user.user_id,
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            Project.company_id == user.company_id,
            Notification.project_id == project_id,
            Notification.type.in_(types),
            Notification.is_read == YN.N,
            Notification.approval_id.not_in(exclude_approval_ids),
            Document.is_deleted == YN.N,
        )
    )
    total = await db.scalar(
        select(func.count()).select_from(base.with_only_columns(Notification.notification_id).subquery()))
    rows = (
        await db.execute(
            base.order_by(Notification.created_at.desc(), Notification.notification_id.desc()).limit(limit)
        )
    ).all()
    return rows, total or 0


async def list_change_responses(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, *,
    responder_team_id: int | None, since: datetime | None, until: datetime | None, document_name: str | None,
):
    """변경 알림과 응답 (받은 시각 최신순). (Notification, DocumentVersion) 목록.
    responder_team_id가 있으면 그 팀이 받은 알림, 없으면 내가 받은 알림. 볼 수 없는 '팀 내부' 문서는 뺀다."""
    query = (
        select(Notification, DocumentVersion)
        .join(ProjectMember, ProjectMember.project_member_id == Notification.to_user_id)
        .join(Project, Project.project_id == Notification.project_id)
        .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(
            Notification.project_id == project_id,
            Notification.type == NotificationType.DOCUMENT_CHANGE,
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            Project.company_id == user.company_id,
            Document.is_deleted == YN.N,
            _readable(team_id),
            ProjectMember.user_id == user.user_id if responder_team_id is None
            else ProjectMember.project_team_id == responder_team_id,
        )
        .order_by(Notification.created_at.desc(), Notification.notification_id.desc())
    )
    if since is not None:
        query = query.where(Notification.created_at >= since)
    if until is not None:
        query = query.where(Notification.created_at < until)
    if document_name:
        query = query.where(func.lower(DocumentVersion.name).contains(document_name.lower()))
    return (await db.execute(query)).all()


async def team_names(db: AsyncSession, project_id: int, team_ids: list[int]) -> dict[int, str]:
    """팀 ID → 이름 (이 프로젝트의 팀만)."""
    if not team_ids:
        return {}
    rows = await db.execute(
        select(ProjectTeam.project_team_id, ProjectTeam.name).where(
            ProjectTeam.project_id == project_id, ProjectTeam.project_team_id.in_(team_ids)
        )
    )
    return dict(rows.all())


async def member_names(db: AsyncSession, project_id: int, member_ids: set[int]) -> dict[int, str]:
    """프로젝트 멤버 ID → "이름(역할)". 지금은 빠진 멤버도 당시 승인자로 답해야 하므로 삭제 여부는 보지 않는다."""
    if not member_ids:
        return {}
    rows = await db.execute(
        select(ProjectMember.project_member_id, User.name, ProjectMember.role)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(ProjectMember.project_id == project_id, ProjectMember.project_member_id.in_(member_ids))
    )
    return {member_id: f"{name}({role.value})" for member_id, name, role in rows.all()}


async def list_open_changes(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, *, limit: int
):
    """반려·승인 대기 변경 (요청 최신순). 주제로 찾은 변경 이력에 참고로 붙인다.
    (DocumentApproval, DocumentVersion) 목록."""
    return (
        await db.execute(
            select(DocumentApproval, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .join(Project, Project.project_id == Document.project_id)
            .where(
                Document.project_id == project_id,
                Project.company_id == user.company_id,
                Document.is_deleted == YN.N,
                DocumentApproval.status.in_([ApprovalStatus.REJECTED, ApprovalStatus.PENDING]),
                _readable(team_id),
            )
            .order_by(DocumentApproval.created_at.desc(), DocumentApproval.approval_id.desc())
            .limit(limit)
        )
    ).all()


async def list_approved_changes(
    db: AsyncSession,
    user: User,
    project_id: int,
    team_id: int | None,
    *,
    since: datetime | None,
    until: datetime | None,
    document_name: str | None,
    limit: int,
):
    """기간 안에 승인된 변경 (승인 시각 최신순).

    (DocumentApproval, DocumentVersion, 팀 이름, 기준 버전 번호, 지금 HEAD인지) 목록과 전체 건수.
    """
    base_version = aliased(DocumentVersion)
    base = (
        select(
            DocumentApproval,
            DocumentVersion,
            ProjectTeam.name.label("team_name"),
            base_version.version_number.label("base_version_number"),
            (Document.head_version_id == DocumentVersion.version_id).label("is_head"),
        )
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .join(Project, Project.project_id == Document.project_id)
        .outerjoin(ProjectTeam, ProjectTeam.project_team_id == DocumentVersion.project_team_id)
        .outerjoin(base_version, base_version.version_id == DocumentVersion.base_version_id)
        .where(
            Document.project_id == project_id,
            Project.company_id == user.company_id,
            Document.is_deleted == YN.N,
            DocumentApproval.status == ApprovalStatus.APPROVED,
            _readable(team_id),
        )
    )
    if since is not None:
        base = base.where(DocumentApproval.decided_at >= since)
    if until is not None:
        base = base.where(DocumentApproval.decided_at < until)
    if document_name:
        # %·_도 글자 그대로 찾는다
        base = base.where(
            func.lower(DocumentVersion.name).contains(document_name.lower(), autoescape=True)
        )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await db.execute(
            base.order_by(
                DocumentApproval.decided_at.desc(), DocumentApproval.approval_id.desc()
            ).limit(limit)
        )
    ).all()
    return rows, total or 0


async def head_owner_teams(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, version_ids: list[int]
) -> dict[int, str]:
    """HEAD 버전 → 소유 팀 이름 (볼 수 있는 문서만). 가정형 영향 질문에서 문단마다 붙인다."""
    if not version_ids:
        return {}
    rows = await db.execute(
        select(DocumentVersion.version_id, ProjectTeam.name)
        .join(Document, Document.head_version_id == DocumentVersion.version_id)
        .join(Project, Document.project_id == Project.project_id)
        .join(ProjectTeam, DocumentVersion.project_team_id == ProjectTeam.project_team_id)
        .where(
            DocumentVersion.version_id.in_(version_ids),
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            Project.company_id == user.company_id,
            _readable(team_id),
        )
    )
    return dict(rows.all())


async def pending_document_ids(db: AsyncSession, project_id: int) -> set[int]:
    """새 버전이 승인 대기 중인 문서 ID."""
    return set((await db.execute(
        select(DocumentVersion.document_id)
        .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(Document.project_id == project_id, DocumentApproval.status == ApprovalStatus.PENDING)
    )).scalars())


async def version_headings(db: AsyncSession, version_id: int) -> list[str]:
    """한 버전 문단들의 제목 ("SCR-007 주문서 > Description")."""
    return list((await db.execute(
        select(DocumentChunk.heading).where(DocumentChunk.version_id == version_id, DocumentChunk.heading.is_not(None))
        .distinct())).scalars())


LITERAL_SCAN = 1000  # 글자로 찾을 때 훑는 문단 수


async def head_passages_with(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, words: list[str], *,
    owner_team: str | None = None, owned: list[str] | None = None, named: str | None = None,
) -> list[dict]:
    """HEAD 문단 중 words 가운데 하나라도 글자 그대로(띄어쓰기 무시) 적힌 것. 검색 결과(hit)와 같은 모양 + 소유 팀.
    owner_team이 있으면 그 팀 문서와, 다른 팀 문서라도 그 팀이 담당하는 산출물(owned)이 적힌 문단만.
    owned를 주지 않으면 그 팀 이름이 적힌 문단(담당 개발팀)을 찾는다. 볼 수 없는 '팀 내부' 문서는 뺀다."""
    if not words:
        return []
    squashed = func.lower(func.replace(DocumentChunk.text, " ", ""))
    query = (
        select(DocumentChunk.chunk_id, DocumentChunk.heading, DocumentChunk.text, DocumentVersion, ProjectTeam.name)
        .join(Document, Document.head_version_id == DocumentChunk.version_id)
        .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
        .join(Project, Project.project_id == Document.project_id)
        .join(ProjectTeam, ProjectTeam.project_team_id == DocumentVersion.project_team_id)
        .where(
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            Project.company_id == user.company_id,
            _readable(team_id),
            or_(*(squashed.contains(word.replace(" ", "").lower(), autoescape=True) for word in words)),
        )
        .order_by(DocumentChunk.version_id, DocumentChunk.chunk_idx)
        .limit(LITERAL_SCAN)
    )
    if named:  # 이 이름이 든 문서만
        query = query.where(func.lower(DocumentVersion.name).contains(named.lower(), autoescape=True))
    if owner_team:
        mentions = [owner_team] if owned is None else owned
        query = query.where(or_(ProjectTeam.name == owner_team,
                                *(column.contains(word, autoescape=True) for word in mentions
                                  for column in (DocumentChunk.text, DocumentChunk.heading))))
    return [
        {"chunk_id": chunk_id, "document_id": version.document_id, "version_id": version.version_id,
         "document_name": version.name, "version_number": version.version_number, "heading": heading, "text": text,
         "owner_team": team}
        for chunk_id, heading, text, version, team in (await db.execute(query)).all()
    ]


async def team_items(db: AsyncSession, user: User, project_id: int, team_id: int | None, team: str) -> list[str]:
    """문서에 team이 담당으로 적힌 산출물 ID (화면 목록·요구사항·테이블 목록)."""
    rows = await head_passages_with(db, user, project_id, team_id, ["담당 개발팀", "담당 업무팀"], owner_team=team)
    return passage_rules.owned_items(rows, team)


async def project_teams(db: AsyncSession, project_id: int) -> list[dict]:
    """프로젝트 팀 이름·담당 업무·키워드 (삭제된 팀 제외)."""
    rows = await db.execute(
        select(ProjectTeam.name, ProjectTeam.description, ProjectTeam.keywords)
        .where(ProjectTeam.project_id == project_id, ProjectTeam.is_deleted == YN.N)
        .order_by(ProjectTeam.project_team_id)
    )
    return [
        {"name": name, "description": description or "", "keywords": list(keywords or [])}
        for name, description, keywords in rows.all()
    ]


async def count_hidden_heads(db: AsyncSession, project_id: int, team_id: int | None) -> int:
    """이 사용자가 볼 수 없는 HEAD 문서 수 ('팀 내부' 다른 팀 문서). 문서 이름은 알리지 않고 수만 쓴다."""
    return await db.scalar(
        select(func.count(Document.document_id))
        .join(DocumentVersion, Document.head_version_id == DocumentVersion.version_id)
        .where(
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            ~_readable(team_id),
        )
    ) or 0


async def head_approved_at(db: AsyncSession, version_ids: list[int]) -> dict[int, datetime]:
    """HEAD 버전이 승인된 시각 (반영일). 승인 기록이 없는 첫 버전은 빠진다."""
    if not version_ids:
        return {}
    rows = await db.execute(
        select(DocumentApproval.version_id, func.max(DocumentApproval.decided_at))
        .where(
            DocumentApproval.version_id.in_(version_ids),
            DocumentApproval.status == ApprovalStatus.APPROVED,
        )
        .group_by(DocumentApproval.version_id)
    )
    return {version_id: decided for version_id, decided in rows.all() if decided}


async def hidden_heads(db: AsyncSession, project_id: int, team_id: int | None) -> list[tuple[str, str | None]]:
    """이 사용자가 볼 수 없는 HEAD 문서의 (이름, 소유 팀). 질문이 이 문서를 가리키는지 맞출 때만 쓴다 (이름은 답에 넣지 않는다)."""
    rows = await db.execute(
        select(DocumentVersion.name, ProjectTeam.name)
        .select_from(Document)
        .join(DocumentVersion, Document.head_version_id == DocumentVersion.version_id)
        .outerjoin(ProjectTeam, DocumentVersion.project_team_id == ProjectTeam.project_team_id)
        .where(
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            ~_readable(team_id),
        )
    )
    return [(name, team) for name, team in rows.all()]


SUBMISSION_LIMIT = 10


async def list_my_submissions(
    db: AsyncSession, user: User, project_id: int, *, document_name: str | None = None,
    since: datetime | None = None, status: ApprovalStatus | None = None, limit: int = SUBMISSION_LIMIT,
):
    """내가 제출한 승인 요청 (최근순). (DocumentApproval, DocumentVersion, 승인권자 이름) 목록.
    내 제출본만 보여 주므로 팀 내부 문서도 그대로 둔다."""
    me = aliased(ProjectMember)
    approver = aliased(ProjectMember)
    approver_user = aliased(User)
    query = (
        select(DocumentApproval, DocumentVersion, approver_user.name)
        .select_from(DocumentApproval)
        .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
        .join(Document, DocumentVersion.document_id == Document.document_id)
        .join(Project, Document.project_id == Project.project_id)
        .join(me, DocumentApproval.from_user_id == me.project_member_id)
        .join(approver, DocumentApproval.to_user_id == approver.project_member_id)
        .join(approver_user, approver.user_id == approver_user.user_id)
        .where(
            Document.project_id == project_id,
            Project.company_id == user.company_id,
            Document.is_deleted == YN.N,
            me.project_id == project_id,
            me.user_id == user.user_id,
        )
        .order_by(DocumentApproval.created_at.desc(), DocumentApproval.approval_id.desc())
        .limit(limit)
    )
    if document_name:
        query = query.where(func.lower(DocumentVersion.name).contains(document_name.lower()))
    if since is not None:
        query = query.where(func.coalesce(DocumentApproval.decided_at, DocumentApproval.created_at) >= since)
    if status is not None:
        query = query.where(DocumentApproval.status == status)
    return (await db.execute(query)).all()


async def my_role(db: AsyncSession, user: User, project_id: int):
    """이 프로젝트에서 내 역할 (PM·PL·MEMBER). 멤버가 아니면 None."""
    return await db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.user_id,
            ProjectMember.is_deleted == YN.N,
        )
    )


async def all_team_names(db: AsyncSession, project_id: int) -> dict[int, str]:
    """프로젝트의 모든 팀 ID → 이름 (삭제된 팀 제외). 질문에 나온 팀을 찾을 때 쓴다."""
    rows = await db.execute(
        select(ProjectTeam.project_team_id, ProjectTeam.name)
        .where(ProjectTeam.project_id == project_id, ProjectTeam.is_deleted == YN.N)
        .order_by(ProjectTeam.project_team_id)
    )
    return dict(rows.all())
