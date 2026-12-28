"""업로드 원본 분석 시작, 진행 상태 조회 및 영향 팀 판정 재시도."""

import json
import secrets
import time
from datetime import UTC, date, datetime

from redis.exceptions import RedisError, WatchError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.document_workflow import IMPACT_TASK
from app.core.enums import (
    AnalysisStatus,
    DocumentGrade,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.documents import repository as doc_repo
from app.documents import (
    storage_service,
    upload_service,
    version_service,
    workflow_state,
)
from app.documents.schemas import (
    DocumentAnalysisRequest,
    DocumentAnalysisResult,
    DocumentAnalysisStartResponse,
    DocumentImpactResult,
    DocumentReviewIssue,
    DocumentReviewResult,
)
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import get_my_project

# 제출자의 영향 팀 판정 재시도 상한.
IMPACT_RETRY_LIMIT = 2


ENQUEUE_FAILED_MESSAGE = "분석을 시작하지 못했습니다. 잠시 후 다시 시도해주세요."


async def _run_document_analysis(record: dict) -> DocumentAnalysisResult:
    """분석은 워커가 한다. 여기서는 대기 상태만 만들고, 분석 ID로 기록을 저장한 뒤 _start_analysis_task로 등록한다.
    워커는 기록의 file_path·file_hash(제출 파일)와 head(현재 HEAD)를 읽어 비교하고, 같은 기록의 result를 갱신한다
    (PENDING → RUNNING → COMPLETED/FAILED). 본문 해시는 record["content"]에 넣는다."""
    return DocumentAnalysisResult(
        version_id=0, status=AnalysisStatus.PENDING, placeholder=False
    )


async def _head_source(
    db: AsyncSession, base_version_id: int | None, company_id: int
) -> dict | None:
    """워커가 비교할 HEAD 파일. _validate_submission이 기준 버전 = HEAD를 이미 확인했다. 새 문서면 None."""
    if base_version_id is None:
        return None
    head = await doc_repo.get_version(db, base_version_id)
    if head is None or not head.s3_path:
        raise NotFoundError("기준 버전 원본을 찾을 수 없습니다.")
    return {
        "storage_key": storage_service.resolve_document_key(head.s3_path, company_id),
        "file_hash": head.file_hash,
        "label": f"v{head.version_number}",
        "document_grade": head.document_grade.value,
    }


def _utc_date(moment: datetime) -> date:
    """DB 시각 → UTC 날짜. 시간대가 없는 값(SQLite)은 UTC로 본다 (worker/past_decisions.to_candidates와 같은 규칙)."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC).date()


async def _impact_input(
    db: AsyncSession,
    *,
    project_id: int,
    owner_team_id: int | None,
    document_id: int | None,
    document_name: str,
    team_private: bool,
    company_id: int,
) -> dict:
    """영향 팀 판정 재료 (워커 app/worker/tasks/impact.py가 DB 없이 쓴다). 팀 정보, 팀 소유 HEAD 문서, 알림 이력(4-6)."""
    teams = await project_repo.get_project_teams(db, project_id)
    versions = await doc_repo.list_team_head_versions(db, project_id)
    today = datetime.now(UTC).date()
    alert_history = [
        {
            "document": version.name,
            "rows": version.analysis_changes,
            "days_ago": days_ago,
            "alerted": alerted,
            "owner_team_id": version.project_team_id,
        }
        for version, approval, alerted in await doc_repo.list_alert_history(db, project_id)
        # 오늘 승인된 것은 뺀다: 같은 날은 순서를 몰라 못 본 것으로 본다 (테스트계획 5단계 4-6, 실험과 같은 규칙)
        if version.analysis_changes and (days_ago := (today - _utc_date(approval.decided_at)).days) > 0
    ]
    return {
        "document_name": document_name,
        "owner_team_id": owner_team_id,
        "document_team_private": team_private,
        "teams": [
            {
                "team_id": team.project_team_id,
                "name": team.name,
                "description": team.description or "",
                "keywords": list(team.keywords or []),
            }
            for team in teams
        ],
        "team_documents": [
            {
                "team_id": version.project_team_id,
                "name": version.name,
                "storage_key": storage_service.resolve_document_key(version.s3_path, company_id),
                "file_hash": version.file_hash,
                "team_private": version.document_grade == DocumentGrade.TEAM_PRIVATE,
            }
            for version in versions
            if version.document_id != document_id  # 바뀌는 문서 자신은 뺀다
        ],
        # 형식은 worker/judge_materials.py 머리말. 판정 워커는 이게 비어 있으면 알림 이력 재료를 끈다 (해시 8717c3fd, v_final은 0c2edc66)
        "alert_history": alert_history,
    }


async def _start_analysis_task(version_id: int, record: dict) -> DocumentAnalysisResult:
    """분석 기록을 저장한 "뒤에" 등록한다 (워커가 기록을 읽으므로). 등록하지 못하면 FAILED로 바꿔 둔다."""
    if await workflow_state.send_task(workflow_state.ANALYZE_TASK, version_id):
        return DocumentAnalysisResult.model_validate(record["result"])
    failed = DocumentAnalysisResult(
        version_id=version_id,
        status=AnalysisStatus.FAILED,
        error=ENQUEUE_FAILED_MESSAGE,
        placeholder=False,
    )
    # 브로커 응답만 유실된 경우 이미 워커가 시작했을 수 있다. 대기 상태만 실패로 전환한다.
    key = workflow_state.analysis_key(version_id)
    try:
        async with workflow_state.redis_client.pipeline() as pipe:
            while True:
                try:
                    await pipe.watch(key)
                    raw = await pipe.get(key)
                    if raw is None:
                        return failed
                    current = json.loads(raw)
                    if current["result"]["status"] != AnalysisStatus.PENDING:
                        return DocumentAnalysisResult.model_validate(current["result"])
                    current["result"] = failed.model_dump(by_alias=True)
                    pipe.multi()
                    pipe.set(key, json.dumps(current, ensure_ascii=False), keepttl=True)
                    await pipe.execute()
                    return failed
                except WatchError:
                    continue
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc


async def _judge_document_impact(record: dict) -> DocumentImpactResult:
    """대기 상태만 만든다. 분석이 끝나면 워커(impact.summarize, impact.judge)가 record["impact"]를 채운다
    (placeholder=False). 판정 재료는 record["impact_input"]."""
    return DocumentImpactResult(placeholder=True)


async def start_document_analysis(
    db: AsyncSession,
    body: DocumentAnalysisRequest,
    current_user: User,
):
    """업로드 원본으로 분석 기록을 만들고 기존 분석·요약·영향 팀 워커를 시작한다."""
    try:
        if body.name is not None and not body.name.strip():
            raise AppError("문서명은 1자 이상 255자 이하여야 합니다.")
        await workflow_state.validate_submission(
            db,
            body.project_id,
            body.project_team_id,
            body.to_user_id,
            body.document_id,
            body.base_version_id,
            current_user,
        )
        if (
            body.project_team_id is None
            and body.document_grade == DocumentGrade.TEAM_PRIVATE
        ):
            raise AppError("팀 없는 PM 문서는 팀 내부 공개 범위를 사용할 수 없습니다.")
        upload_id = body.upload_id
        if upload_id is None:
            uploaded = await upload_service.upload_document_file(
                db, body.file, body.project_id, current_user
            )
            upload_id = uploaded.upload_id
        upload = await upload_service.load_uploaded_file(upload_id, body.project_id, current_user)
        if await doc_repo.get_submission_by_upload_id(db, upload_id) is not None:
            raise ConflictError(
                "이미 승인 요청에 사용한 파일입니다. 새 파일을 업로드해주세요."
            )
        original_filename = upload["filename"]
        name = upload_service.normalize_nfc(body.name.strip() if body.name is not None else original_filename)
        if not name or len(name) > 255:
            raise AppError("문서명은 1자 이상 255자 이하여야 합니다.")
        stored_filename = upload["stored_filename"]
        key = upload["storage_key"]
        record = {
            "upload_id": upload_id,
            "user_id": current_user.user_id,
            "company_id": current_user.company_id,
            "project_id": body.project_id,
            "project_team_id": body.project_team_id,
            "to_user_id": body.to_user_id,
            "document_id": body.document_id,
            "base_version_id": body.base_version_id,
            "name": name,
            "document_grade": body.document_grade.value,
            "original_filename": original_filename,
            "stored_filename": stored_filename,
            "file_path": key,
            "file_size": upload["file_size"],
            "file_hash": upload["file_hash"],
            # 워커가 DB 없이 비교하도록 HEAD 파일을 같이 넣는다. 기준 버전은 HEAD와 같아야 하므로 base는 비운다
            "head": await _head_source(
                db, body.base_version_id, current_user.company_id
            ),
            "base": None,
            "impact_input": await _impact_input(
                db,
                project_id=body.project_id,
                owner_team_id=body.project_team_id,
                document_id=body.document_id,
                document_name=name,
                team_private=body.document_grade == DocumentGrade.TEAM_PRIVATE,
                company_id=current_user.company_id,
            ),
            "created_at": datetime.now(UTC).isoformat(),
            "analysis_queued_at": time.time(),
        }
        # JS Number의 정수 정밀도 범위 안에서 발급하는 Redis 전용 ID.
        # DB sequence는 승인 요청 전까지 사용하지 않는다.
        # ID가 겹쳐 다시 발급할 때는 동일한 접수 정보의 version_id만 바꾼다.
        if not await storage_service.storage_call("exists", key):
            raise NotFoundError("분석할 업로드 파일을 찾을 수 없습니다.")
        result = await _run_document_analysis(record)
        impact = await _judge_document_impact(record)
        for _ in range(5):
            version_id = secrets.randbits(52) or 1
            result = result.model_copy(update={"version_id": version_id})
            record["result"] = result.model_dump(by_alias=True)
            record["impact"] = impact.model_dump()
            if await workflow_state.save_analysis(version_id, record, create=True):
                break
        else:
            raise ServiceUnavailableError(
                "분석 ID를 발급하지 못했습니다. 다시 시도해주세요."
            )
        result = await _start_analysis_task(version_id, record)
        return DocumentAnalysisStartResponse(
            version_id=version_id,
            document_id=body.document_id,
            status=result.status,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_path=record["file_path"],
            file_size=record["file_size"],
            user_id=current_user.user_id,
            project_id=body.project_id,
            placeholder=result.placeholder,
        )
    finally:
        if body.file is not None:
            await body.file.close()


async def get_document_analysis_result(
    db: AsyncSession, version_id: int, current_user: User
):
    # 이 경로의 ID는 Redis 분석 ID다. 제출 이후에는 영속화한 결과를 우선한다.
    saved = await doc_repo.get_version_by_analysis_id(db, version_id)
    if saved is not None and version_service.has_analysis_snapshot(saved.analysis_metadata):
        result = await version_service.get_version_analysis(db, saved.version_id, current_user)
        return result.model_copy(update={"version_id": version_id})
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    return DocumentAnalysisResult.model_validate(record["result"])


async def get_document_impact_result(db: AsyncSession, version_id: int, current_user: User):
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 영향 팀 결과를 조회해주세요.")
    return DocumentImpactResult.model_validate(record["impact"])


async def retry_document_impact(db: AsyncSession, version_id: int, current_user: User) -> DocumentImpactResult:
    """실패한 영향 팀 판정을 다시 등록한다. 제출자 본인만, 승인 요청 전에만, IMPACT_RETRY_LIMIT번까지.
    LLM이 설정되지 않은 실패(not_configured)는 다시 해도 같으므로 받지 않는다."""
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    # 승인 요청과 같은 잠금: 다시 시도와 승인 요청이 겹치지 않게 하고, 연속 클릭도 한 번만 등록한다
    await doc_repo.lock_analysis_submission(db, version_id)
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 영향 팀 판정을 다시 시도해주세요.")
    if "approval_request" in record:
        raise ConflictError("이미 승인 요청을 보낸 제출입니다.")
    impact = record.get("impact") or {}
    error = impact.get("teamsError")
    if not impact.get("teamsReady") or error is None:
        raise ConflictError("다시 시도할 영향 팀 판정 실패가 없습니다.")
    if not impact.get("summaryReady"):
        # 요약 작업이 아직 이 기록을 쓰는 중이면 겹쳐 쓸 수 있다. 요약(수 초)이 끝난 뒤 받는다
        raise ConflictError("요약이 만들어진 뒤 다시 시도해주세요.")
    if error == "not_configured":
        raise ConflictError("영향 팀 판정 서비스가 설정되지 않아 다시 시도할 수 없습니다. 팀을 직접 선택해주세요.")
    retries = int(record.get("impact_retries") or 0)
    if retries >= IMPACT_RETRY_LIMIT:
        raise ConflictError("영향 팀 판정은 더 다시 시도할 수 없습니다. 팀을 직접 선택해주세요.")

    previous = json.loads(json.dumps(record))
    record["impact"] = {
        **impact,
        "impactTeams": [],
        "teamsReady": False,
        "teamsError": None,
        "placeholder": True,
    }
    record["impact_retries"] = retries + 1
    record.setdefault("impact_running", {}).pop("judge", None)
    record.setdefault("impact_dispatch", {})["judge"] = {"generation": retries + 1, "published_at": time.time()}
    record["impact_queued_at"] = time.time()
    # 멈춘 판정 정리(maintenance)가 만든 시각이 아니라 이 시각부터 재도록
    record["impact_retried_at"] = datetime.now(UTC).isoformat()
    log = record.get("impact_log") or {}
    log.pop("judge_error", None)
    record["impact_log"] = log
    await workflow_state.save_analysis(version_id, record)
    if not await workflow_state.send_task(IMPACT_TASK, version_id, retries + 1):
        await workflow_state.save_analysis(version_id, previous)
        raise ServiceUnavailableError("영향 팀 판정을 다시 시작하지 못했습니다. 잠시 후 다시 시도해주세요.")
    return DocumentImpactResult.model_validate(record["impact"])


async def get_document_review_result(
    db: AsyncSession, version_id: int, current_user: User
) -> DocumentReviewResult:
    """웹 워커의 진행 상태와 사용자용 실패 정보를 승인 요청 없이 조회한다."""
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    result = DocumentReviewResult(
        analysis=DocumentAnalysisResult.model_validate(record["result"]),
        approval_requested="approval_response" in record,
        requires_document_read=record.get("document_id") is not None,
    )
    if result.analysis.status != AnalysisStatus.COMPLETED:
        return result
    result.impact = DocumentImpactResult.model_validate(record["impact"])
    log = record.get("impact_log") or {}
    for key, stage, label in (
        ("summary_error", "summary", "3줄 요약"),
        ("judge_error", "impact", "영향 팀 판정"),
    ):
        if not log.get(key):
            continue
        code = "not_configured" if log[key] == "no_api_key" else "generation_failed"
        if code == "not_configured":
            message = f"{label} 서비스가 설정되지 않았습니다. 관리자에게 설정을 확인해주세요."
        elif stage == "impact":
            message = "영향 팀 판정을 완료하지 못했습니다. 다시 시도하거나 알림 보낼 팀을 직접 선택해주세요."
        else:
            message = f"{label}을 완료하지 못했습니다. 대체 결과가 있으면 직접 확인해주세요."
        result.issues.append(DocumentReviewIssue(stage=stage, code=code, message=message))
    return result
