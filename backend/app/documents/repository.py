import hashlib

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    ProjectMemberRole,
)
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
    VersionTeamImpact,
)
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectTeam


async def list_pending_approval_requests(db: AsyncSession, project_id: int, user: User):
    approver = aliased(ProjectMember)
    submitter = aliased(ProjectMember)
    return (
        await db.execute(
            select(DocumentApproval, DocumentVersion, User.name, ProjectTeam.name)
            .select_from(DocumentApproval)
            .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .join(Project, Document.project_id == Project.project_id)
            .join(approver, DocumentApproval.to_user_id == approver.project_member_id)
            .join(submitter, DocumentApproval.from_user_id == submitter.project_member_id)
            .join(User, submitter.user_id == User.user_id)
            .outerjoin(ProjectTeam, DocumentVersion.project_team_id == ProjectTeam.project_team_id)
            .where(
                Document.project_id == project_id,
                Project.company_id == user.company_id,
                approver.project_id == project_id,
                approver.user_id == user.user_id,
                approver.is_deleted == YN.N,
                Document.is_deleted == YN.N,
                DocumentApproval.status == ApprovalStatus.PENDING,
                or_(
                    approver.role == ProjectMemberRole.PM,
                    and_(
                        approver.role == ProjectMemberRole.PL,
                        submitter.project_team_id.is_not(None),
                        approver.project_team_id == submitter.project_team_id,
                    ),
                ),
            )
            .order_by(DocumentApproval.created_at.desc(), DocumentApproval.approval_id.desc())
        )
    ).all()


async def list_team_head_versions(db: AsyncSession, project_id: int):
    """영향 팀 판정 재료: 프로젝트에서 팀이 소유한 HEAD 버전 (삭제된 문서·삭제된 팀·팀 없는 문서 제외)."""
    return (
        await db.scalars(
            select(DocumentVersion)
            .join(Document, Document.head_version_id == DocumentVersion.version_id)
            .join(ProjectTeam, ProjectTeam.project_team_id == DocumentVersion.project_team_id)
            .where(
                Document.project_id == project_id,
                Document.is_deleted == YN.N,
                ProjectTeam.project_id == project_id,
                ProjectTeam.is_deleted == YN.N,
                DocumentVersion.s3_path.is_not(None),
            )
            .order_by(DocumentVersion.version_id)
        )
    ).all()


async def list_head_documents(db: AsyncSession, user: User, project_id: int):
    """HEAD 문서와 (버전, 팀 이름, 제출자, 승인 대기 여부, 반영 시각). 최근에 반영된 순."""
    uploader = aliased(ProjectMember)
    pending = (
        select(DocumentApproval.approval_id)
        .join(
            DocumentVersion,
            DocumentApproval.version_id == DocumentVersion.version_id,
        )
        .where(
            DocumentVersion.document_id == Document.document_id,
            DocumentApproval.status == ApprovalStatus.PENDING,
        )
        .correlate(Document)
        .exists()
    )
    return (
        await db.execute(
            select(
                Document,
                DocumentVersion,
                ProjectTeam.name,
                User.name,
                pending,
                DocumentApproval.decided_at,
            )
            .select_from(Document)
            .join(
                DocumentVersion,
                Document.head_version_id == DocumentVersion.version_id,
            )
            .outerjoin(
                DocumentApproval,
                DocumentApproval.version_id == DocumentVersion.version_id,
            )
            .join(Project, Document.project_id == Project.project_id)
            .join(
                ProjectMember,
                ProjectMember.project_id == Project.project_id,
            )
            .outerjoin(
                ProjectTeam,
                DocumentVersion.project_team_id == ProjectTeam.project_team_id,
            )
            .join(
                uploader,
                DocumentVersion.upload_user == uploader.project_member_id,
            )
            .join(User, uploader.user_id == User.user_id)
            .where(
                Document.project_id == project_id,
                Project.company_id == user.company_id,
                ProjectMember.user_id == user.user_id,
                ProjectMember.is_deleted == YN.N,
                Document.is_deleted == YN.N,
                or_(
                    DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
                    DocumentVersion.project_team_id == ProjectMember.project_team_id,
                ),
            )
            .order_by(
                func.coalesce(DocumentApproval.decided_at, DocumentVersion.created_at).desc()
            )
        )
    ).all()


async def list_duplicate_candidates(db: AsyncSession, user: User, project_id: int):
    """업로드 중복 검사 대상: 이 사용자가 볼 수 있는 문서의 HEAD 버전과 승인 대기 버전.
    팀 내부 문서는 목록(list_head_documents)과 같은 규칙으로 소유 팀에게만 보인다."""
    pending = (
        select(DocumentApproval.approval_id)
        .where(
            DocumentApproval.version_id == DocumentVersion.version_id,
            DocumentApproval.status == ApprovalStatus.PENDING,
        )
        .exists()
    )
    member = aliased(ProjectMember)
    return (
        await db.execute(
            select(Document, DocumentVersion, ProjectTeam.name, pending)
            .select_from(DocumentVersion)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .join(Project, Document.project_id == Project.project_id)
            .join(member, member.project_id == Project.project_id)
            .outerjoin(
                ProjectTeam,
                DocumentVersion.project_team_id == ProjectTeam.project_team_id,
            )
            .where(
                Document.project_id == project_id,
                Project.company_id == user.company_id,
                member.user_id == user.user_id,
                member.is_deleted == YN.N,
                Document.is_deleted == YN.N,
                or_(Document.head_version_id == DocumentVersion.version_id, pending),
                or_(
                    DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
                    DocumentVersion.project_team_id == member.project_team_id,
                ),
            )
        )
    ).all()


async def get_document_for_update(db: AsyncSession, document_id: int):
    # 같은 문서의 동시 업로드를 직렬화한다.
    return await db.scalar(
        select(Document)
        .where(
            Document.document_id == document_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def storage_key_is_referenced(db: AsyncSession, key: str) -> bool:
    return bool(await db.scalar(select(exists().where(DocumentVersion.s3_path == key))))


async def version_has_chunks(db: AsyncSession, version_id: int) -> bool:
    return bool(await db.scalar(select(exists().where(DocumentChunk.version_id == version_id))))


async def get_version(db: AsyncSession, version_id: int):
    return await db.get(DocumentVersion, version_id)


async def get_version_for_update(db: AsyncSession, version_id: int):
    return await db.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.version_id == version_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def get_document(db: AsyncSession, document_id: int):
    return await db.get(Document, document_id)


async def get_download_version(db: AsyncSession, company_id: int, filename: str):
    match = DocumentVersion.s3_path == filename
    if "/" not in filename:
        match = DocumentVersion.s3_path.endswith("/" + filename, autoescape=True)
    return await db.scalar(
        select(DocumentVersion)
        .join(Document, DocumentVersion.document_id == Document.document_id)
        .join(Project, Document.project_id == Project.project_id)
        .where(Project.company_id == company_id, match)
    )


async def get_version_by_analysis_id(db: AsyncSession, analysis_id: int):
    return await db.scalar(
        select(DocumentVersion).where(DocumentVersion.analysis_id == analysis_id)
    )


async def get_version_approval(db: AsyncSession, version_id: int):
    return await db.scalar(
        select(DocumentApproval).where(DocumentApproval.version_id == version_id)
    )


async def get_version_detail(db: AsyncSession, version_id: int):
    """열람 권한 확인 후 문서 상세 화면에 필요한 이름과 버전 번호를 조회한다."""
    submitter = aliased(ProjectMember)
    submitter_user = aliased(User)
    approver = aliased(ProjectMember)
    approver_user = aliased(User)
    head = aliased(DocumentVersion)
    base = aliased(DocumentVersion)
    return (
        await db.execute(
            select(
                ProjectTeam.name.label("team"),
                submitter_user.name.label("submitter"),
                submitter_user.user_id.label("submitter_user_id"),
                approver_user.name.label("approver"),
                approver_user.user_id.label("approver_user_id"),
                head.version_number.label("head_version_number"),
                base.version_number.label("base_version_number"),
            )
            .select_from(DocumentVersion)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .outerjoin(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
            .outerjoin(ProjectTeam, ProjectTeam.project_team_id == DocumentVersion.project_team_id)
            .join(submitter, submitter.project_member_id == func.coalesce(
                DocumentApproval.from_user_id, DocumentVersion.upload_user,
            ))
            .join(submitter_user, submitter_user.user_id == submitter.user_id)
            .outerjoin(approver, approver.project_member_id == DocumentApproval.to_user_id)
            .outerjoin(approver_user, approver_user.user_id == approver.user_id)
            .outerjoin(head, head.version_id == Document.head_version_id)
            .outerjoin(base, base.version_id == DocumentVersion.base_version_id)
            .where(DocumentVersion.version_id == version_id)
        )
    ).one_or_none()


async def get_latest_document_version(db: AsyncSession, document_id: int):
    # 첫 승인 전에는 HEAD가 없어 가장 최근 제출 버전으로 문서 소유 팀을 판단한다.
    return await db.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.created_at.desc(), DocumentVersion.version_id.desc())
        .limit(1)
    )


async def update_document_approval_policy(
    db: AsyncSession, document: Document, need_approval: YN
) -> None:
    document.need_approval = need_approval
    await db.flush()


async def lock_analysis_submission(db: AsyncSession, analysis_id: int):
    # 운영 PostgreSQL에서 프로세스/워커 사이의 동일 제출 INSERT를 직렬화한다.
    # 음수 키를 사용해 일반 DB ID 기반 잠금과 구분한다. commit/rollback 시 자동 해제.
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(select(func.pg_advisory_xact_lock(-analysis_id)))


async def lock_upload_submission(db: AsyncSession, upload_id: str):
    # 같은 원본의 서로 다른 분석 ID에서 발생하는 중복 제출도 직렬화한다.
    if db.get_bind().dialect.name == "postgresql":
        identifier = int.from_bytes(hashlib.sha256(upload_id.encode()).digest()[:8], "big") % (2**52)
        await db.execute(select(func.pg_advisory_xact_lock(-(2**52 + identifier))))


async def get_submission_by_upload_id(db: AsyncSession, upload_id: str):
    return (await db.execute(
        select(Document, DocumentVersion, DocumentApproval)
        .select_from(DocumentVersion)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
        .where(DocumentVersion.analysis_metadata["upload_id"].as_string() == upload_id)
    )).one_or_none()


async def get_submission_by_path(
    db: AsyncSession, file_path: str, version_id: int | None = None,
    analysis_id: int | None = None,
):
    return (
        await db.execute(
            select(Document, DocumentVersion, DocumentApproval)
            .select_from(DocumentVersion)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .join(
                DocumentApproval,
                DocumentApproval.version_id == DocumentVersion.version_id,
            )
            .where(
                or_(
                    DocumentVersion.s3_path == file_path,
                    DocumentVersion.version_id == version_id,
                    DocumentVersion.analysis_id == analysis_id if analysis_id is not None else False,
                )
            )
        )
    ).one_or_none()


async def get_approval_for_version(db: AsyncSession, version_id: int):
    return await db.scalar(
        select(DocumentApproval)
        .where(
            DocumentApproval.version_id == version_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def get_approval(db: AsyncSession, approval_id: int):
    return await db.get(DocumentApproval, approval_id)


async def next_version_number(db: AsyncSession, document_id: int) -> int:
    # 호출자는 document 행을 잠가 승인 번호 부여를 직렬화해야 한다.
    maximum = await db.scalar(
        select(func.max(DocumentVersion.version_number))
        .join(
            DocumentApproval,
            DocumentApproval.version_id == DocumentVersion.version_id,
        )
        .where(
            DocumentVersion.document_id == document_id,
            DocumentApproval.status == ApprovalStatus.APPROVED,
        )
    )
    return (maximum or 0) + 1


async def has_pending_approval(db: AsyncSession, document_id: int) -> bool:
    return (
        await db.scalar(
            select(DocumentApproval.approval_id)
            .join(
                DocumentVersion,
                DocumentApproval.version_id == DocumentVersion.version_id,
            )
            .where(
                DocumentVersion.document_id == document_id,
                DocumentApproval.status == ApprovalStatus.PENDING,
            )
            .limit(1)
        )
        is not None
    )


async def create_document(db: AsyncSession, project_id: int) -> Document:
    document = Document(project_id=project_id, head_version_id=None)
    db.add(document)
    await db.flush()
    return document


async def create_document_version(
    db: AsyncSession,
    *,
    document_id: int,
    project_team_id: int | None,
    name: str,
    upload_user: int,
    version_number: int | None,
    base_version_id: int | None,
    s3_path: str,
    file_hash: str,
    document_grade: DocumentGrade,
    analysis_id: int | None = None,
    analysis_changes: list[dict] | None = None,
    change_view: dict | None = None,
    summary: list[str] | None = None,
    analysis_metadata: dict | None = None,
) -> DocumentVersion:
    version = DocumentVersion(
        document_id=document_id,
        project_team_id=project_team_id,
        name=name,
        upload_user=upload_user,
        version_number=version_number,
        base_version_id=base_version_id,
        s3_path=s3_path,
        file_hash=file_hash,
        document_grade=document_grade,
        analysis_id=analysis_id,
        analysis_changes=analysis_changes if analysis_changes is not None else [],
        change_view=change_view,
        summary=summary if summary is not None else [],
        analysis_metadata=analysis_metadata,
    )
    db.add(version)
    await db.flush()
    return version


async def create_document_approval(
    db: AsyncSession,
    *,
    version_id: int,
    to_user_id: int,
    from_user_id: int,
    approval_mode: ApprovalMode = ApprovalMode.NORMAL,
) -> DocumentApproval:
    approval = DocumentApproval(
        version_id=version_id,
        to_user_id=to_user_id,
        from_user_id=from_user_id,
        is_self_approval=YN.Y if to_user_id == from_user_id else YN.N,
        approval_mode=approval_mode,
        status=ApprovalStatus.PENDING,
    )
    db.add(approval)
    await db.flush()
    return approval


async def add_team_impacts(db: AsyncSession, rows: list[VersionTeamImpact]) -> None:
    """영향 판정 줄을 넣는다. commit은 호출자가 맡는다."""
    for row in rows:
        db.add(row)
    if rows:
        await db.flush()


async def get_latest_team_impacts(db: AsyncSession, version_id: int) -> dict[int, VersionTeamImpact]:
    """버전의 팀별 최신 판정 줄 (팀 ID → 줄). 승인권자가 바꾼 팀은 새 줄이 쌓이므로 impact_id가 가장 큰 줄이 최신이다."""
    rows = (
        await db.scalars(
            select(VersionTeamImpact)
            .where(VersionTeamImpact.version_id == version_id)
            .order_by(VersionTeamImpact.impact_id)
        )
    ).all()
    return {row.project_team_id: row for row in rows}


async def list_alert_history(
    db: AsyncSession, project_id: int, limit: int = 100,
) -> list[tuple[DocumentVersion, DocumentApproval, dict[int, bool]]]:
    """영향 팀 판정 재료 4-6 알림 이력: 승인된 변경과 그때 팀마다 확정한 알림 (최근 승인 limit건).

    - 같은 프로젝트, 승인된 버전만. 팀 내부 문서는 뺀다 (다른 팀 판정에 그 문서 이야기를 넣지 않는다, 규칙 3)
    - 알림 = 버전·팀마다 최신 줄(승인권자가 고쳤으면 그 줄)의 final_affected. AI 판정이 없던 버전(경미 등)은 줄이 없어 빠진다
    반환: (버전, 승인, 팀 ID → 알림을 받았는지). 최근 승인부터
    """
    versions = (
        await db.execute(
            select(DocumentVersion, DocumentApproval)
            .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .where(
                Document.project_id == project_id,
                DocumentApproval.status == ApprovalStatus.APPROVED,
                DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
            )
            .order_by(DocumentApproval.decided_at.desc(), DocumentVersion.version_id.desc())
            .limit(limit)
        )
    ).all()
    if not versions:
        return []
    latest = (
        select(
            VersionTeamImpact.version_id,
            VersionTeamImpact.project_team_id,
            VersionTeamImpact.final_affected,
            func.row_number().over(
                partition_by=(VersionTeamImpact.version_id, VersionTeamImpact.project_team_id),
                order_by=VersionTeamImpact.impact_id.desc(),
            ).label("nth"),
        )
        .where(VersionTeamImpact.version_id.in_([version.version_id for version, _ in versions]))
        .subquery()
    )
    alerted: dict[int, dict[int, bool]] = {}
    for version_id, team_id, final in (
        await db.execute(
            select(latest.c.version_id, latest.c.project_team_id, latest.c.final_affected)
            .where(latest.c.nth == 1, latest.c.final_affected.is_not(None))
        )
    ).all():
        alerted.setdefault(version_id, {})[team_id] = final == YN.Y
    return [(version, approval, alerted[version.version_id]) for version, approval in versions if version.version_id in alerted]


async def list_past_team_impacts(
    db: AsyncSession, project_id: int, team_ids: set[int], per_team: int = 200, *, all_outcomes: bool = False,
) -> list[tuple[VersionTeamImpact, str, int]]:
    """다음 판정에 참고할 과거 기록 (판정팀 합의 12/18).

    - 같은 프로젝트, 승인된 버전만 (승인 대기·반려·취소는 확정되지 않은 판단이라 뺀다)
    - 버전·팀마다 최신 줄 (승인권자가 고쳤으면 그 줄)에서 AI 판정과 최종 선택이 다른 것만 (추가·제외)
      all_outcomes=True면 같은 것도 (판정기 수정 3: AI가 맞힌 확정 결과도 기록으로 쓴다)
    - 팀마다 결정이 최근인 per_team건까지 (조회가 느려지지 않게. 기간 제한은 두지 않는다)
    반환: (판정 줄, 그 버전의 문서 이름, 그 버전의 제출자 project_member_id)
    """
    if not team_ids:
        return []
    latest = (
        select(
            VersionTeamImpact.impact_id,
            func.row_number().over(
                partition_by=(VersionTeamImpact.version_id, VersionTeamImpact.project_team_id),
                order_by=VersionTeamImpact.impact_id.desc(),
            ).label("nth"),
        )
        .join(DocumentVersion, DocumentVersion.version_id == VersionTeamImpact.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .join(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
        .where(
            Document.project_id == project_id,
            DocumentApproval.status == ApprovalStatus.APPROVED,
            VersionTeamImpact.project_team_id.in_(team_ids),
        )
        .subquery()
    )
    ranked = (
        select(
            VersionTeamImpact.impact_id,
            func.row_number().over(
                partition_by=VersionTeamImpact.project_team_id,
                order_by=(VersionTeamImpact.decided_at.desc(), VersionTeamImpact.impact_id.desc()),
            ).label("recent"),
        )
        .join(latest, and_(latest.c.impact_id == VersionTeamImpact.impact_id, latest.c.nth == 1))
        .where(
            VersionTeamImpact.ai_affected.is_not(None) & VersionTeamImpact.final_affected.is_not(None) if all_outcomes
            else VersionTeamImpact.ai_affected != VersionTeamImpact.final_affected
        )
        .subquery()
    )
    rows = await db.execute(
        select(VersionTeamImpact, DocumentVersion.name, DocumentVersion.upload_user)
        .join(ranked, and_(ranked.c.impact_id == VersionTeamImpact.impact_id, ranked.c.recent <= per_team))
        .join(DocumentVersion, DocumentVersion.version_id == VersionTeamImpact.version_id)
        .order_by(VersionTeamImpact.project_team_id, VersionTeamImpact.decided_at.desc())
    )
    return [(impact, name, submitter) for impact, name, submitter in rows.all()]
