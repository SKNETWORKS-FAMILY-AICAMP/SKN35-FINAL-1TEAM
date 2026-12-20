"""문서 분석 임시 상태, 제출 권한 및 Celery 작업 등록."""

import json
import logging

import anyio
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    YN,
    ProjectMemberRole,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.redis_keys import analysis_key
from app.db.redis import redis_client
from app.documents import repository as doc_repo
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import can_approve, can_upload
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)

# 승인 요청 전 Redis 분석 기록의 보존 기간.
ANALYSIS_TTL = 24 * 60 * 60


# DB 분석 스냅샷 스키마 버전.
ANALYSIS_SCHEMA_VERSION = 1


# 작업 이름으로 큐에 등록하여 API가 파서·임베딩 모델을 불러오지 않도록 한다.
PREPARE_TASK = "documents.prepare_upload"
ANALYZE_TASK = "documents.analyze_version"
EMBED_TASK = "documents.embed_version"


async def save_analysis(
    version_id: int, record: dict, *, create: bool = False, persist: bool = False
) -> bool:
    """create: 새 기록 (만료 ANALYSIS_TTL). persist: 만료를 없앤다 (승인 요청 뒤에는 취소·조회가 이 기록을 쓴다).
    둘 다 아니면 남은 만료 시간을 유지한다."""
    try:
        saved = await redis_client.set(
            analysis_key(version_id),
            json.dumps(record, ensure_ascii=False),
            nx=create,
            ex=ANALYSIS_TTL if create else None,
            keepttl=not (create or persist),
        )
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc
    return bool(saved)


async def load_owned_analysis(db: AsyncSession, version_id: int, current_user: User) -> dict:
    try:
        raw = await redis_client.get(analysis_key(version_id))
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("문서 분석 정보를 찾을 수 없습니다.")
    record = json.loads(raw)
    if record["company_id"] != current_user.company_id:
        raise NotFoundError("문서 분석 정보를 찾을 수 없습니다.")
    if record["user_id"] != current_user.user_id:
        raise ForbiddenError("제출자만 분석 결과와 승인 요청을 처리할 수 있습니다.")
    # 영속화된 제출의 Redis 분석 결과도 HEAD 논리 삭제 이후에는 열람할 수 없다.
    document_id = record.get("document_id") or record.get("approval_response", {}).get("document_id")
    if document_id is None and "approval_request" in record:
        saved = await doc_repo.get_version_by_analysis_id(db, version_id)
        if saved is not None:
            document_id = saved.document_id
    if document_id is not None:
        document = await doc_repo.get_document(db, document_id)
        if document is None or (document.is_deleted == YN.Y and document.head_version_id is not None):
            raise NotFoundError("문서를 찾을 수 없습니다.")
    return record


async def validate_submission(
    db: AsyncSession,
    project_id: int,
    team_id: int | None,
    approver_id: int,
    document_id: int | None,
    base_version_id: int | None,
    current_user: User,
):
    """분석 시작과 최종 저장 시 권한·기준 HEAD를 각각 확인한다. DB 쓰기는 하지 않는다."""
    project = await project_repo.get_company_project(db, project_id, current_user.company_id)
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    member = await project_repo.get_project_member(db, project_id, current_user.user_id)
    if member is None or not can_upload(project, member, team_id):
        raise ForbiddenError(
            "소유 팀 문서만 새 버전을 올릴 수 있습니다. 다른 팀 문서는 소유 팀 PL에게 요청하세요."
        )
    if team_id is not None:
        team = await project_repo.get_project_team(db, project_id, team_id)
        if team is None:
            raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")
    elif document_id is None and member.role != ProjectMemberRole.PM:
        raise ForbiddenError("PM만 팀 없이 문서를 제출할 수 있습니다.")
    document = None
    if document_id is not None:
        document = await doc_repo.get_document_for_update(db, document_id)
        if (
            document is None
            or document.is_deleted == YN.Y
            or document.project_id != project_id
        ):
            raise NotFoundError("문서를 찾을 수 없습니다.")
        base = await doc_repo.get_version(db, base_version_id)
        if base is None or base.document_id != document_id:
            raise AppError("기준 버전이 해당 문서의 버전이 아닙니다.")
        if base.project_team_id != team_id:
            raise ForbiddenError("문서 소유 팀이 일치하지 않습니다.")
        if document.head_version_id != base.version_id or base.version_number is None:
            raise ConflictError("현재 승인된 HEAD와 기준 버전이 다릅니다.")
        if await doc_repo.has_pending_approval(db, document_id):
            raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")

    approver = await project_repo.get_project_member_by_id(db, project_id, approver_id)
    if approver is None:
        raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")

    # 프론트는 SKIP도 본인의 멤버 ID를 보낸다. 클라이언트의 역할/모드를 믿지않고 잠근 문서의 DB 정책으로만 승인 생략 여부를 판정한다.
    skip = document is not None and document.need_approval == YN.N
    self_approval = approver.project_member_id == member.project_member_id

    if self_approval and member.role == ProjectMemberRole.MEMBER and not skip:
        raise ForbiddenError("MEMBER는 본인을 승인자로 지정할 수 없습니다.")

    if not (skip and self_approval) and not can_approve(project, approver, member):
        raise ForbiddenError("선택한 멤버에게 이 제출의 승인 권한이 없습니다.")

    return document, member, approver


async def send_task(name: str, *args) -> bool:
    """작업을 큐에 넣는다. 브로커(Redis) 호출이 동기라 스레드에서 보낸다. 실패하면 False."""
    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(name, args=list(args))
        )
        return True
    except Exception:
        logger.exception("작업 등록 실패: %s", name)
        return False
