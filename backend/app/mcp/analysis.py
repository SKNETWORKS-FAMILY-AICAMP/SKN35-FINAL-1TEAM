"""MCP의 업로드 → 기존 문서 분석 → 승인 전 결과 조회 흐름."""

import hashlib
import json
from typing import Literal

import anyio
from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import AnalysisStatus, DocumentGrade
from app.core.exceptions import AppError, ConflictError, ForbiddenError
from app.documents import service, workflow_state
from app.documents.schemas import DocumentAnalysisRequest
from app.projects import service as project_service


class AnalysisParameters(BaseModel):
    """웹 document-analysis API의 인자. 사용자·회사·파일 경로는 서버가 결정한다."""

    model_config = ConfigDict(extra="forbid")

    document_mode: Literal["new", "existing"] | None = Field(
        default=None,
        description="새 문서 new 또는 기존 문서 새 버전 existing. 의도가 불명확하면 질문한다.",
    )
    project_team_id: int | None = Field(default=None, gt=0)
    to_user_id: int | None = Field(
        default=None,
        gt=0,
        description="승인 후보의 project_member_id. 승인 요청은 보내지 않는다.",
    )
    document_id: int | None = Field(default=None, gt=0)
    base_version_id: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    document_grade: DocumentGrade = DocumentGrade.PROJECT_PRIVATE


async def resolve_parameters(db, user, project_id, upload_id, parameters, *, can_read):
    project, member = await project_service.get_my_project(db, user, project_id)
    values = parameters.model_dump(exclude={"document_mode"})
    missing = []
    mode = parameters.document_mode
    if mode is None and parameters.document_id is not None:
        mode = "existing"
    if mode is None:
        missing.append(
            {
                "field": "document_mode",
                "question": "새 문서로 등록할까요, 기존 문서의 새 버전인가요?",
            }
        )
    if mode == "new" and (
        parameters.document_id is not None or parameters.base_version_id is not None
    ):
        raise AppError("새 문서에는 document_id와 base_version_id를 지정하지 않습니다.")
    selected = None
    if mode == "existing":
        if not can_read:
            raise ForbiddenError(
                "기존 문서 분석에는 documents:read 권한이 필요합니다. 연결 권한을 확인해주세요."
            )
        if parameters.document_id is None:
            missing.append(
                {"field": "document_id", "question": "어떤 기존 문서의 새 버전인가요?"}
            )
        else:
            documents = await service.list_documents(db, user, project_id)
            selected = next(
                (
                    item
                    for item in documents
                    if item.documentId == parameters.document_id
                ),
                None,
            )
            if selected is None or not project_service.can_upload(
                project, member, selected.projectTeamId
            ):
                raise ForbiddenError("선택한 문서의 새 버전을 분석할 권한이 없습니다.")
            if selected.pending:
                raise ConflictError("이미 승인 대기 중인 문서입니다.")
            if values["project_team_id"] is None:
                values["project_team_id"] = selected.projectTeamId
            if values["base_version_id"] is None:
                values["base_version_id"] = selected.headVersionId
    elif values["project_team_id"] is None:
        values["project_team_id"] = member.project_team_id
    approvers = await project_service.get_approver_candidates(db, user, project_id)
    if values["to_user_id"] is None:
        if approvers.self_approval or (
            selected is not None and selected.approvalPolicy == "SKIP"
        ):
            values["to_user_id"] = member.project_member_id
        elif len(approvers.approvers) == 1:
            values["to_user_id"] = approvers.approvers[0].project_member_id
        else:
            missing.append(
                {
                    "field": "to_user_id",
                    "question": "분석 API에 사용할 승인 후보를 선택해주세요. 아직 승인 요청은 보내지 않습니다.",
                }
            )
    if missing:
        return None, missing
    return DocumentAnalysisRequest(
        upload_id=upload_id, project_id=project_id, **values
    ), []


async def review_progress(db, user, analysis_id, *, can_read):
    review = await service.get_document_review_result(db, analysis_id, user)
    if review.requires_document_read and not can_read:
        raise ForbiddenError(
            "기존 문서 분석 결과에는 documents:read 권한이 필요합니다."
        )
    analysis = review.analysis
    data = {
        "analysis_id": analysis_id,
        "analysis": analysis.model_dump(mode="json", by_alias=True),
        "impact": review.impact.model_dump(mode="json") if review.impact else None,
        "issues": [issue.model_dump() for issue in review.issues],
        "approval_requested": review.approval_requested,
    }
    if analysis.status == AnalysisStatus.FAILED:
        data.update(
            status="failed",
            stage="analysis",
            message=analysis.error or "문서 분석에 실패했습니다. 파일을 확인해주세요.",
        )
    elif analysis.status != AnalysisStatus.COMPLETED:
        data.update(
            status="processing",
            stage="analysis",
            message="문서 검사·파싱·변경 분석을 진행하고 있습니다.",
        )
    elif review.impact is None or not (
        review.impact.summaryReady and review.impact.teamsReady
    ):
        data.update(
            status="processing",
            stage="impact",
            message="문서 분석이 끝났으며 영향 팀 판정과 3줄 요약을 진행하고 있습니다.",
        )
    elif review.issues:
        data.update(
            status="completed_with_errors",
            stage="review",
            message="문서 분석은 끝났지만 일부 후속 작업이 실패했습니다. 성공한 결과와 실패 사유를 함께 안내해주세요.",
        )
    else:
        data.update(
            status="completed",
            stage="review",
            message="문서 분석·영향 팀 판정·요약이 완료되었습니다. 결과를 안내하고 사용자의 승인 요청 지시가 있으면 제출 도구로 이어가세요.",
        )
    if data["status"] == "processing":
        data["next_action"] = {
            "tool": "get_document_analysis",
            "arguments": {"analysis_id": analysis_id},
            "retry_after_seconds": 2,
        }
    elif (
        data["status"] in ("completed", "completed_with_errors")
        and not review.approval_requested
    ):
        data["approval_submission"] = {
            "tool": "request_document_approval",
            "required_scope": "documents:submit",
            "arguments": {
                "analysis_id": analysis_id,
                "teams": [team.name for team in review.impact.impactTeams if team.checked],
            },
            "optional_fields": ["exclude_reason", "summary_override", "confirm_no_impact"],
            "policy": "사용자가 승인 요청을 지시한 경우 호출합니다. 제안된 영향 팀을 확인하고 부분 실패가 있으면 issues를 안내합니다. 자기 승인·승인 생략·경미한 변경은 즉시 반영될 수 있습니다.",
        }
    return data


async def analyze_upload(db, user, project_id, upload_id, parameters, *, can_read):
    """업로드 소유권을 확인하고, 한 업로드의 같은 입력으로는 분석을 중복 등록하지 않는다."""
    upload = await service.get_uploaded_document_info(db, upload_id, project_id, user)
    key = f"mcp:document-analysis:{upload_id}"
    cached = await workflow_state.redis_client.get(key)
    if cached and parameters is None:
        return {
            **upload.model_dump(),
            **await review_progress(
                db, user, json.loads(cached)["analysis_id"], can_read=can_read
            ),
        }
    body, missing = await resolve_parameters(
        db,
        user,
        project_id,
        upload_id,
        parameters or AnalysisParameters(),
        can_read=can_read,
    )
    if missing:
        return {
            **upload.model_dump(),
            "status": "uploaded",
            "workflow_status": "needs_input",
            "stage": "analysis_parameters",
            "approval_requested": False,
            "missing_fields": missing,
            "message": "파일 검사·저장이 끝났습니다. 필요한 선택을 확인한 뒤 같은 upload_id로 분석을 이어가세요.",
            "next_action": {
                "tool": "analyze_uploaded_document",
                "arguments": {"project_id": project_id, "upload_id": upload_id},
            },
        }
    fingerprint = hashlib.sha256(
        body.model_dump_json(exclude={"file"}).encode()
    ).hexdigest()
    if cached:
        saved = json.loads(cached)
        if saved["fingerprint"] != fingerprint:
            raise ConflictError(
                "이 업로드는 다른 조건으로 분석을 시작했습니다. 기존 결과를 조회하거나 새 파일을 업로드해주세요."
            )
        return {
            **upload.model_dump(),
            **await review_progress(db, user, saved["analysis_id"], can_read=can_read),
        }
    lock = workflow_state.redis_client.lock(key + ":lock", timeout=60, blocking=False)
    if not await lock.acquire():
        raise ConflictError(
            "이 업로드의 분석 시작을 처리하고 있습니다. 잠시 후 같은 upload_id로 다시 조회해주세요."
        )
    try:
        # 응답 유실 후 재시도와 동시에 들어온 같은 업로드를 직렬화한다.
        cached = await workflow_state.redis_client.get(key)
        if cached:
            saved = json.loads(cached)
            if saved["fingerprint"] != fingerprint:
                raise ConflictError("이미 다른 조건으로 분석 중인 업로드입니다.")
            return {
                **upload.model_dump(),
                **await review_progress(
                    db, user, saved["analysis_id"], can_read=can_read
                ),
            }
        with anyio.CancelScope(shield=True):
            started = await service.start_document_analysis(db, body, user)
            await workflow_state.redis_client.set(
                key,
                json.dumps(
                    {"analysis_id": started.version_id, "fingerprint": fingerprint}
                ),
                ex=workflow_state.ANALYSIS_TTL,
            )
        return {
            **upload.model_dump(),
            **await review_progress(db, user, started.version_id, can_read=can_read),
        }
    finally:
        with anyio.CancelScope(shield=True):
            await lock.release()
