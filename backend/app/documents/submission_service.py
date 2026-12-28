"""분석 결과의 승인 요청 저장 및 즉시 승인 정책 적용."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.document_workflow import (
    MINOR_POLICY_VERSION,
    format_change_text,
    ready_flags,
    stored_change_rows,
)
from app.core.document_workflow import (
    is_minor as _is_minor,
)
from app.core.enums import (
    YN,
    AnalysisStatus,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
)
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.documents import approval_state, storage_service, workflow_state
from app.documents import repository as doc_repo
from app.documents.models import VersionTeamImpact
from app.documents.schemas import (
    ApprovalRequest,
    ApprovalRequestResponse,
    DocumentAnalysisResult,
)
from app.notifications import service as notification_service
from app.notifications.schemas import ImpactNotificationTargets
from app.organizations.models import User
from app.pipeline.entities.extract import extract_ids
from app.projects import repository as project_repo

# 과거 판정 재료로 남길 변경 근거 문장 길이.
CHANGE_TEXT_CHARS = 200
# 과거 기록에 남기는 변경 ID 수 상한 (판정기 수정 3: 같은 문서·같은 ID 기록을 찾는다. judge/inputs.PAST_IDS와 같다)
CHANGE_IDS = 20


def _submitted_temp_key(record: dict, company_id: int) -> str:
    return storage_service.resolve_document_key(record["file_path"], company_id, area="temp")


def _judged_rows(record: dict) -> list[dict]:
    """판정에 넣은 변경 행 (워커 impact._rows와 같은 순서, 노이즈 행 제외 → 근거 번호 no는 이 목록의 1부터).
    새 문서는 분석 작업이 넣어 둔 new_document_rows. 그것도 없으면(배포 전 기록) 빈 목록."""
    return [row for row in stored_change_rows(record) or [] if not row.get("노이즈")]


def _change_text(row: dict) -> str:
    """판정 근거 문장을 관련 문단 검색과 같은 형식으로 보관한다."""
    text = format_change_text(*(str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값")))
    return text.strip()[:CHANGE_TEXT_CHARS]


def _team_impact_rows(
    record: dict,
    version_id: int,
    team_ids: set[int],
    selected_ids: set[int],
    decided_by: int,
    exclude_reason: str = "",
) -> list[VersionTeamImpact]:
    """AI 판정(워커가 impact_log.judge.teams에 남긴 팀별 원본)과 사람이 확정한 값을 팀마다 한 줄로 만든다.
    판정이 실패했거나 LLM을 부르지 않았으면(바뀐 내용 없음 등) AI 제안이 없으므로 만들지 않는다.
    team_ids: 지금 프로젝트의 팀 (삭제된 팀은 빼고 쓴다). exclude_reason은 AI가 '있음'인데 사람이 뺀 팀에만 둔다."""
    if (record.get("impact") or {}).get("teamsError"):
        return []
    judge = (record.get("impact_log") or {}).get("judge") or {}
    if not judge.get("teams") or not judge.get("model"):
        return []
    locations = judge.get("change_locations") or {}
    judged_rows = _judged_rows(record)
    # 이 변경에 나온 산출물 ID (판정기 수정 3: 다음 판정이 같은 문서·같은 ID 기록을 먼저 고른다)
    change_ids = sorted(frozenset().union(*(
        extract_ids(*(str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값"))) for row in judged_rows
    )))[:CHANGE_IDS]
    judged_at = judge.get("judged_at")
    now = datetime.now(UTC)
    rows = []
    for item in judge["teams"]:
        team_id = item["team_id"]
        if team_id not in team_ids:
            continue
        final = team_id in selected_ids
        evidence = dict(item.get("evidence") or {})
        evidence["change_locations"] = {
            str(no): locations[str(no)] for no in evidence.get("change_nos", []) if str(no) in locations
        }
        # 과거 기록용 변경 문장: 첫 근거 행, 근거가 없으면('추가' 기록은 AI가 '없음'이라 비어 있다) 첫 변경 행
        cited = [no for no in evidence.get("change_nos", []) if 1 <= no <= len(judged_rows)]
        source = judged_rows[cited[0] - 1] if cited else (judged_rows[0] if judged_rows else None)
        if source is not None and (text := _change_text(source)):
            evidence["change_text"] = text
        if change_ids:
            evidence["change_ids"] = change_ids
        rows.append(VersionTeamImpact(
            version_id=version_id,
            project_team_id=team_id,
            ai_affected=YN.Y if item["affected"] else YN.N,
            ai_confidence=item["confidence"],
            ai_reason=item.get("reason") or None,
            ai_evidence=evidence,
            ai_source=item.get("source") or "llm",
            ai_model=str(judge["model"])[:100],
            ai_prompt_version=str(judge.get("prompt_version") or "")[:50],
            ai_prompt_hash=str(judge.get("prompt_hash") or "")[:8],
            ai_judged_at=datetime.fromisoformat(judged_at) if judged_at else now,
            final_affected=YN.Y if final else YN.N,
            decided_by=decided_by,
            decided_at=now,
            exclude_reason=(exclude_reason.strip() or None) if item["affected"] and not final else None,
        ))
    return rows


def _final_summary(record: dict, body: ApprovalRequest) -> list[str]:
    # 공백뿐인 수정본은 수정하지 않은 것으로 보고 AI 요약을 유지한다.
    override = [
        line.strip() for line in body.summaryOverride.splitlines() if line.strip()
    ]
    if override:
        return override
    return [
        line.strip()
        for line in record.get("impact", {}).get("summary", [])
        if line.strip()
    ]


async def request_document_approval(
    db: AsyncSession,
    version_id: int,
    body: ApprovalRequest,
    current_user: User,
    *,
    before_commit: Callable[[ApprovalRequestResponse], Awaitable[None]] | None = None,
) -> ApprovalRequestResponse:
    """승인 요청과 before_commit의 필수 기록을 함께 확정한 뒤 후처리한다."""
    record = await workflow_state.load_owned_analysis(db, version_id, current_user)
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 승인 요청을 보내주세요.")
    promotion = None
    deliveries = []
    try:
        # 같은 Redis ID의 동시 요청을 DB 트랜잭션 잠금으로 직렬화한다.
        # Redis 저장 실패/응답 유실 후 재시도도 DB에서 확인해 중복 INSERT를 막는다.
        await doc_repo.lock_analysis_submission(db, version_id)
        record = await workflow_state.load_owned_analysis(db, version_id, current_user)
        saved_version_id = record.get("approval_response", {}).get("version_id")
        existing = await doc_repo.get_submission_by_path(
            db, record["file_path"], saved_version_id, analysis_id=version_id
        )
        if existing is not None:
            document, version, approval = existing
            member = await project_repo.get_project_member(
                db, document.project_id, current_user.user_id
            )
            if member is None or version.upload_user != member.project_member_id:
                raise ForbiddenError("제출자만 승인 요청을 처리할 수 있습니다.")
            if record.get("approval_request") != body.model_dump():
                raise ConflictError("이미 다른 내용으로 승인 요청한 제출입니다.")
        else:
            team_private = record["document_grade"] == DocumentGrade.TEAM_PRIVATE
            minor = _is_minor(record)
            if record.get("minor_policy_version") != MINOR_POLICY_VERSION:
                raise ConflictError("문서 변경 판단 기준이 업데이트되었습니다. 문서를 다시 분석해주세요.")
            # 판정·요약이 끝나기 전에 보내면 영향 팀 0개·빈 요약으로 확정된다. 경미한 변경은 둘 다 쓰지 않는다.
            # 요약은 제출자가 직접 작성했으면 기다리지 않는다 (재시도 경로는 이미 확정된 제출이라 검사하지 않는다)
            if not minor:
                summary_ready, teams_ready = ready_flags(record.get("impact") or {})
                if not team_private and not teams_ready:
                    raise ConflictError("영향 팀 판정이 끝난 뒤 승인 요청을 보내주세요.")
                if not summary_ready and not body.summaryOverride.strip():
                    raise ConflictError(
                        "요약이 만들어진 뒤 승인 요청을 보내거나 요약을 직접 작성해주세요."
                    )
                # 판정이 실패했으면 AI 제안이 없다. 팀 0개는 제출자가 '영향 팀 없음'을 직접 확인했을 때만 받는다
                if (
                    not team_private
                    and (record.get("impact") or {}).get("teamsError")
                    and not body.teams
                    and not body.confirmNoImpact
                ):
                    raise ConflictError(
                        "영향 팀 판정이 실패했습니다. 알림 보낼 팀을 선택하거나 '영향 팀 없음'을 확인해주세요."
                    )
            upload_id = record.get("upload_id")
            if upload_id is not None:
                await doc_repo.lock_upload_submission(db, upload_id)
                if (
                    await doc_repo.get_submission_by_upload_id(db, upload_id)
                    is not None
                ):
                    raise ConflictError(
                        "이미 다른 분석으로 승인 요청한 업로드 파일입니다."
                    )
            document, member, approver = await workflow_state.validate_submission(
                db,
                record["project_id"],
                record["project_team_id"],
                record["to_user_id"],
                record["document_id"],
                record["base_version_id"],
                current_user,
            )
            teams = await project_repo.get_project_teams(db, record["project_id"])
            approval_state.validate_impact_teams(teams, body.teams)
            # 제외 사유(excludeReason)는 선택 입력이다 (판정 개선용). 없어도 승인 요청을 막지 않는다
            source = storage_service.resolve_document_key(record["file_path"], current_user.company_id)
            target = _submitted_temp_key(record, current_user.company_id)
            if not await storage_service.storage_call("exists", source):
                raise NotFoundError("분석한 제출 파일을 찾을 수 없습니다.")
            async with storage_service.open_storage(source) as path:
                await storage_service.verify_file_hash(path, record["file_hash"])
            record["approval_request"] = body.model_dump()
            # 최초 업로드 때부터 temp에 있으므로 승인 요청 시 원본을 다시 저장/이동하지 않는다.
            if document is None:
                document = await doc_repo.create_document(db, record["project_id"])
            # 스키마를 통과한 마스킹 결과만 보존한다. 영향 팀·제외 사유는 포함하지 않는다.
            analysis = DocumentAnalysisResult.model_validate(
                record["result"]
            ).model_dump(mode="json", by_alias=True)
            final_summary = _final_summary(record, body)
            targets = ImpactNotificationTargets(
                project_id=record["project_id"],
                team_ids=[
                    team.project_team_id
                    for team in teams
                    if not team_private and team.name in body.teams
                    and team.project_team_id != record["project_team_id"]
                ],
                summary="\n".join(final_summary),
            )
            version = await doc_repo.create_document_version(
                db,
                document_id=document.document_id,
                project_team_id=record["project_team_id"],
                name=record["name"],
                upload_user=member.project_member_id,
                version_number=None,
                base_version_id=record["base_version_id"],
                s3_path=target,
                file_hash=record["file_hash"],
                document_grade=DocumentGrade(record["document_grade"]),
                analysis_id=version_id,
                analysis_changes=analysis["changes"],
                change_view=analysis["view"],
                summary=final_summary,
                analysis_metadata={
                    "schema_version": workflow_state.ANALYSIS_SCHEMA_VERSION,
                    "upload_id": record.get("upload_id"),
                    "file_size": record["file_size"],
                    "original_filename": record["original_filename"],
                    **{
                        key: analysis[key]
                        for key in (
                            "parser",
                            "overwrite",
                            "warnings",
                            "pii",
                            "minor",
                            "placeholder",
                        )
                    },
                    # 워커가 넣은 본문 해시 {hash, version, paragraph_count}. file_hash(파일 바이트)와 별개로 같은 내용 감지용
                    "content": record.get("content"),
                    "notification_targets": targets.model_dump(mode="json"),
                },
            )
            # AI 판정과 제출자의 최종 선택을 팀마다 남긴다 (추가/제외 기록 → 다음 판정의 과거 기록)
            if not minor and not team_private:
                await doc_repo.add_team_impacts(
                    db,
                    _team_impact_rows(
                        record,
                        version.version_id,
                        {
                            team.project_team_id for team in teams
                            if team.project_team_id != record["project_team_id"]
                        },
                        set(targets.team_ids),
                        member.project_member_id,
                        body.excludeReason,
                    ),
                )
            skip = document.need_approval == YN.N
            self_approval = approver.project_member_id == member.project_member_id
            # 경미한 변경은 문서 설정·승인권자와 관계없이 바로 반영한다. 클라이언트 값이 아니라 워커가 저장한 분석 결과로 판단한다
            mode = (
                ApprovalMode.MINOR
                if minor
                else ApprovalMode.SKIP
                if skip
                else ApprovalMode.SELF
                if self_approval
                else ApprovalMode.NORMAL
            )
            approval = await doc_repo.create_document_approval(
                db,
                version_id=version.version_id,
                to_user_id=member.project_member_id
                if skip or minor
                else approver.project_member_id,
                from_user_id=member.project_member_id,
                approval_mode=mode,
            )
            if mode != ApprovalMode.NORMAL:
                promotion = await approval_state.promote_submission_to_head(
                    db, document, version, current_user.company_id
                )
                await approval_state.complete_approval(db, document, version, approval)
                # 경미한 변경은 영향 팀 알림을 보내지 않는다 (오타마다 알림이 가면 알림 피로). 기록에는 '자동 반영(경미)'로 남는다
                if mode != ApprovalMode.MINOR:
                    deliveries.extend(
                        await notification_service.create_impact_notifications(
                            db, approval, version, targets
                        )
                    )
            else:
                deliveries.append(
                    await notification_service.create_approval_notification(
                        db, approval, version.name
                    )
                )
        response = ApprovalRequestResponse(
            analysis_version_id=version_id,
            document_id=document.document_id,
            version_id=version.version_id,
            approval_id=approval.approval_id,
            version_number=version.version_number,
            status=approval.status,
            is_self_approval=approval.is_self_approval,
            approval_mode=approval.approval_mode,
        )
        if before_commit is not None:
            await before_commit(response)
        # 필수 감사 기록 실패 시 Redis에 제출 완료 표시도 남기지 않는다.
        # DB 커밋 실패/응답 유실 후의 재시도는 위 DB 조회로 복구한다.
        await workflow_state.save_analysis(version_id, record, persist=True)
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await approval_state.after_approval_commit(
        promotion, version.version_id,
        approved=(
            existing is None
            and approval.approval_mode != ApprovalMode.NORMAL
            and approval.status == ApprovalStatus.APPROVED
        ),
    )
    await notification_service.send_notifications(deliveries)
    # DB commit 이후 Redis 실패 시 DB를 취소하지 않는다. 재요청은 위 DB 조회로 복구한다.
    record["approval_response"] = response.model_dump(mode="json")
    await workflow_state.save_analysis(version_id, record)
    return response
