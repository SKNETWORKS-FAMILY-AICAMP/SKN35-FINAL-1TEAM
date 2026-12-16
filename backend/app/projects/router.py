from app.auth.dependencies import CurrentUser
from app.core.types import IdPath
from app.db.session import SessionDep
from app.projects import overview, service
from app.projects.schemas import (
    ApproverListResponse,
    InvitationResponse,
    ProjectCreateRequest,
    ProjectCreateResponse,
    ProjectDetailResponse,
    ProjectInvitationCreateRequest,
    ProjectListResponse,
    ProjectMemberDetail,
    ProjectMemberListResponse,
    ProjectMembersCreateRequest,
    ProjectMembersCreateResponse,
    ProjectMemberUpdateRequest,
    ProjectOverviewResponse,
    ProjectPMUpdateRequest,
    ProjectTeamCreateRequest,
    ProjectTeamListResponse,
    ProjectTeamResponse,
    ProjectTeamUpdateRequest,
    ProjectUpdateRequest,
)
from fastapi import APIRouter, status

router = APIRouter(prefix="/projects", tags=["projects"])
invitations_router = APIRouter(prefix="/invitations", tags=["invitations"])


# 프로젝트 생성: 로그인 사용자의 회사에 만들고 생성자를 PM으로 등록
@router.post(
    "",
    response_model=ProjectCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    body: ProjectCreateRequest, db: SessionDep, current_user: CurrentUser
):
    return await service.create_project(db, current_user, body.name)


# 프로젝트 멤버 일괄 추가: PM(모든 팀), PL(자기 팀)만 가능
@router.post(
    "/{project_id}/members",
    response_model=ProjectMembersCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_project_members(
    project_id: IdPath,
    body: ProjectMembersCreateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    members = await service.add_project_members(db, current_user, project_id, body)
    return {"members": members}


# 내 프로젝트 목록 조회
@router.get("", response_model=ProjectListResponse)
async def get_my_projects(db: SessionDep, current_user: CurrentUser):
    projects = await service.get_my_projects(db, current_user)
    return {"projects": projects}


# 프로젝트 상세 조회: 프로젝트 멤버만 가능
@router.get("/{project_id}", response_model=ProjectDetailResponse)
async def get_project_detail(
    project_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    return await service.get_project_detail(db, current_user, project_id)


# 프로젝트 수정: PM만 가능, 이름·진행 상태(START·END) 중 보낸 항목만 변경
@router.patch("/{project_id}", response_model=ProjectDetailResponse)
async def update_project(
    project_id: IdPath,
    body: ProjectUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_project(db, current_user, project_id, body)


# PM 재지정: 현재 PM 또는 회사 ADMIN만 가능, 기존 PM은 프로젝트에서 제외
@router.put("/{project_id}/pm", response_model=ProjectMemberDetail)
async def update_project_pm(
    project_id: IdPath,
    body: ProjectPMUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_project_pm(db, current_user, project_id, body.user_id)


# 프로젝트 멤버 목록 조회: 프로젝트 멤버만 가능
@router.get("/{project_id}/members", response_model=ProjectMemberListResponse)
async def get_project_members(
    project_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    members = await service.get_project_members(db, current_user, project_id)
    return {"members": members}


# 승인권자 후보 조회: 내 팀 PL + PM, PM·PL 본인은 자기 승인
@router.get("/{project_id}/approvers", response_model=ApproverListResponse)
async def get_approver_candidates(
    project_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    return await service.get_approver_candidates(db, current_user, project_id)


# 프로젝트 멤버 역할 변경: PM(모든 팀), PL(자기 팀)만 가능, PL 권한 부여·해제
@router.patch(
    "/{project_id}/members/{project_member_id}",
    response_model=ProjectMemberDetail,
)
async def update_project_member(
    project_id: IdPath,
    project_member_id: IdPath,
    body: ProjectMemberUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_project_member(
        db, current_user, project_id, project_member_id, body
    )


# 프로젝트 멤버 삭제(소프트 삭제): PM(모든 팀), PL(자기 팀)만 가능, PM·팀의 마지막 PL 제외
@router.delete(
    "/{project_id}/members/{project_member_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project_member(
    project_id: IdPath,
    project_member_id: IdPath,
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.delete_project_member(
        db, current_user, project_id, project_member_id
    )


# 팀 정보 수정: PM(모든 팀), 그 팀 PL만 가능, 이름·설명·키워드 중 보낸 항목만 변경
@router.patch(
    "/{project_id}/teams/{project_team_id}", response_model=ProjectTeamResponse
)
async def update_project_team(
    project_id: IdPath,
    project_team_id: IdPath,
    body: ProjectTeamUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_project_team(
        db, current_user, project_id, project_team_id, body
    )


# 팀 삭제(소프트 삭제): PM만 가능, 팀의 PL·멤버도 함께 삭제하고 대기 중 멤버 초대는 취소
@router.delete(
    "/{project_id}/teams/{project_team_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_project_team(
    project_id: IdPath,
    project_team_id: IdPath,
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.delete_project_team(db, current_user, project_id, project_team_id)


# 전체 현황: PM·PMO만 가능 (문서 상태·승인 대기·변경 알림 응답·팀별 미응답)
@router.get("/{project_id}/overview", response_model=ProjectOverviewResponse)
async def get_project_overview(project_id: IdPath, db: SessionDep, current_user: CurrentUser):
    return await overview.get_project_overview(db, current_user, project_id)


# 프로젝트 팀 목록 조회: 프로젝트 멤버만 가능 (팀별 PL 목록 포함)
@router.get("/{project_id}/teams", response_model=ProjectTeamListResponse)
async def get_project_teams(project_id: IdPath, db: SessionDep, current_user: CurrentUser):
    teams = await service.get_project_teams(db, current_user, project_id)
    return {"teams": teams}


# PL 초대: PM만 가능, 같은 회사 직원을 PL로 초대하고 초대 메일 발송
@router.post(
    "/{project_id}/invitations",
    response_model=list[InvitationResponse],
    status_code=status.HTTP_201_CREATED,
)
async def invite_pls(
    project_id: IdPath,
    body: ProjectInvitationCreateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.invite_pls(db, current_user, project_id, body.user_ids)


# 프로젝트 초대 목록 조회: PM은 모든 초대, PL은 자기 팀 멤버 초대만
@router.get("/{project_id}/invitations", response_model=list[InvitationResponse])
async def get_project_invitations(
    project_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    return await service.get_project_invitations(db, current_user, project_id)


# 초대 취소: 대기 중 초대만. PM(모든 초대), PL(자기 팀 멤버 초대)만 가능
@router.delete(
    "/{project_id}/invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def cancel_project_invitation(
    project_id: IdPath,
    invitation_id: IdPath,
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.cancel_project_invitation(
        db, current_user, project_id, invitation_id
    )


# 내가 받은 대기 중 초대 목록 조회
@invitations_router.get("", response_model=list[InvitationResponse])
async def get_my_invitations(db: SessionDep, current_user: CurrentUser):
    return await service.get_my_invitations(db, current_user)


# 초대 수락: 초대받은 본인만 가능
# PL 초대는 팀 생성 폼(body)으로 팀을 만들고, 멤버 초대는 body 없이 그 팀에 참여
@invitations_router.post(
    "/{invitation_id}/accept",
    response_model=ProjectTeamResponse,
    status_code=status.HTTP_201_CREATED,
)
async def accept_invitation(
    invitation_id: IdPath,
    db: SessionDep,
    current_user: CurrentUser,
    body: ProjectTeamCreateRequest | None = None,
):
    return await service.accept_invitation(db, current_user, invitation_id, body)


# 초대 거절: 초대받은 본인만, 대기 중 초대만 가능
@invitations_router.delete(
    "/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def decline_invitation(
    invitation_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    await service.decline_invitation(db, current_user, invitation_id)
