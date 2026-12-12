import logging
from collections.abc import Awaitable
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import mailer
from app.core.enums import YN
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.organizations import repository as user_repo
from app.organizations.models import User, UserLevel, UserStatus
from app.projects import repository as project_repo
from app.projects.models import (
    InvitationKind,
    Project,
    ProjectInvitation,
    ProjectMember,
    ProjectMemberRole,
    ProjectStatus,
)
from app.projects.schemas import (
    ApproverItem,
    ApproverListResponse,
    InvitationResponse,
    ProjectDetailResponse,
    ProjectListItem,
    ProjectMemberDetail,
    ProjectMembersCreateRequest,
    ProjectMemberUpdateRequest,
    ProjectTeamCreateRequest,
    ProjectTeamPL,
    ProjectTeamResponse,
    ProjectTeamUpdateRequest,
    ProjectUpdateRequest,
)

logger = logging.getLogger(__name__)

PROJECT_CREATOR_LEVELS = {UserLevel.MANAGER, UserLevel.ADMIN}


# 로그인 사용자의 회사에 프로젝트를 만들고 생성자를 팀 없는 PM 멤버로 등록
async def create_project(db: AsyncSession, current_user: User, name: str) -> Project:
    if current_user.user_type not in PROJECT_CREATOR_LEVELS:
        raise ForbiddenError("프로젝트 생성 권한이 없습니다.")

    project = await project_repo.create_project(db, current_user.company_id, name)

    await project_repo.create_project_members(
        db,
        [
            ProjectMember(
                project_id=project.project_id,
                project_team_id=None,
                user_id=current_user.user_id,
                role=ProjectMemberRole.PM,
            )
        ],
    )

    return project


# 같은 회사 직원 여러 명을 프로젝트 팀에 추가 (전부 성공 또는 전부 실패)
# PM: 모든 팀에 PL·MEMBER 추가 / PL: 자기 팀에 PL·MEMBER 추가
async def add_project_members(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    body: ProjectMembersCreateRequest,
) -> list[ProjectMember]:
    project, requester = await get_my_project(db, current_user, project_id)
    _ensure_project_open(project)

    if requester.role == ProjectMemberRole.MEMBER:
        raise ForbiddenError("프로젝트 멤버를 추가할 권한이 없습니다.")

    team_ids = list({member.project_team_id for member in body.members})
    teams = await project_repo.get_project_teams_by_ids(db, project_id, team_ids)

    if len(teams) != len(team_ids):
        raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")

    if requester.role == ProjectMemberRole.PL:
        for member in body.members:
            if member.project_team_id != requester.project_team_id:
                raise ForbiddenError("자기 팀에만 멤버를 추가할 수 있습니다.")

    user_ids = [member.user_id for member in body.members]
    targets = await user_repo.get_active_users_by_ids(db, user_ids)

    if len(targets) != len(user_ids) or any(
        target.company_id != current_user.company_id for target in targets
    ):
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if await project_repo.get_existing_member_user_ids(db, project_id, user_ids):
        raise ConflictError("이미 프로젝트 멤버인 사용자가 포함되어 있습니다.")

    # 대기 중 초대가 남은 채로 멤버가 되면 그 초대를 수락할 수 없어 목록에 계속 남음
    if await project_repo.get_pending_invitation_user_ids(db, project_id, user_ids):
        raise ConflictError(
            "대기 중인 초대가 있는 사용자가 포함되어 있습니다. 초대를 먼저 취소해주세요."
        )

    members = [
        ProjectMember(
            project_id=project_id,
            project_team_id=member.project_team_id,
            user_id=member.user_id,
            role=member.role,
        )
        for member in body.members
    ]

    try:
        return await _save_members(db, project_id, members)
    except IntegrityError:
        raise ConflictError(
            "이미 프로젝트 멤버인 사용자가 포함되어 있습니다."
        ) from None


# 내가 멤버인 프로젝트와 내 멤버 정보 조회, 아니면 404 (PM도 팀 없는 멤버)
async def get_my_project(
    db: AsyncSession, current_user: User, project_id: int
) -> tuple[Project, ProjectMember]:
    if current_user.company_id is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    project = await project_repo.get_company_project(
        db, project_id, current_user.company_id
    )
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    member = await project_repo.get_project_member(db, project_id, current_user.user_id)
    if member is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    return project, member


# 종료된 프로젝트에는 초대·멤버 추가 불가
def _ensure_project_open(project: Project) -> None:
    if project.status == ProjectStatus.END:
        raise ConflictError("종료된 프로젝트입니다.")


# 멤버 저장: 삭제된 멤버 행이 있으면 팀·역할을 바꿔 복구, 없으면 새로 생성
# ((project_id, user_id) 유니크라 다시 참여해도 행은 하나)
async def _save_members(
    db: AsyncSession, project_id: int, members: list[ProjectMember]
) -> list[ProjectMember]:
    deleted = await project_repo.get_deleted_members_by_user_ids(
        db, project_id, [member.user_id for member in members]
    )
    saved: list[ProjectMember] = []
    new_members: list[ProjectMember] = []

    for member in members:
        row = deleted.get(member.user_id)

        if row is None:
            new_members.append(member)
            saved.append(member)
            continue

        row.project_team_id = member.project_team_id
        row.role = member.role
        row.is_deleted = YN.N
        saved.append(row)

    await project_repo.create_project_members(db, new_members)
    return saved


# 프로젝트 PM 확인: 회사 프로젝트·멤버가 아니면 404, PM이 아니면 403
async def _get_pm_project(
    db: AsyncSession, current_user: User, project_id: int
) -> tuple[Project, ProjectMember]:
    project, member = await get_my_project(db, current_user, project_id)

    if not is_pm(member):
        raise ForbiddenError("프로젝트 PM만 할 수 있습니다.")

    return project, member


# 내가 속한 프로젝트 목록 조회
async def get_my_projects(
    db: AsyncSession, current_user: User
) -> list[ProjectListItem]:
    if current_user.company_id is None:
        return []

    rows = await project_repo.get_user_projects(
        db, current_user.user_id, current_user.company_id
    )

    return [
        ProjectListItem(
            project_id=project.project_id,
            name=project.name,
            status=project.status,
            created_at=project.created_at,
            my_role=role,
        )
        for project, role in rows
    ]


# 프로젝트 상세 조회: 프로젝트 멤버만 가능
async def get_project_detail(
    db: AsyncSession, current_user: User, project_id: int
) -> ProjectDetailResponse:
    project, member = await get_my_project(db, current_user, project_id)

    return ProjectDetailResponse(
        project_id=project.project_id,
        name=project.name,
        status=project.status,
        created_at=project.created_at,
        updated_at=project.updated_at,
        my_role=member.role,
        my_project_team_id=member.project_team_id,
    )


# 프로젝트 수정: PM만 가능, 이름·진행 상태(START·END) 중 보낸 항목만 변경
async def update_project(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    body: ProjectUpdateRequest,
) -> ProjectDetailResponse:
    project, member = await _get_pm_project(db, current_user, project_id)

    if body.name is not None:
        project.name = body.name
    if body.status is not None:
        project.status = body.status

    await db.flush()

    return ProjectDetailResponse(
        project_id=project.project_id,
        name=project.name,
        status=project.status,
        created_at=project.created_at,
        updated_at=project.updated_at,
        my_role=member.role,
        my_project_team_id=member.project_team_id,
    )


# PM 재지정: 현재 PM 또는 회사 ADMIN만 가능
# 새 PM이 프로젝트 멤버면 팀에서 빠져 PM이 되고(그 팀의 마지막 PL이면 불가),
# 멤버가 아니면 PM으로 참여 (대기 중 초대는 삭제). 기존 PM은 프로젝트에서 제외
async def update_project_pm(
    db: AsyncSession, current_user: User, project_id: int, user_id: int
) -> ProjectMemberDetail:
    if current_user.company_id is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    project = await project_repo.get_company_project_for_update(
        db, project_id, current_user.company_id
    )
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    pm = await project_repo.get_pm_member(db, project_id)
    is_requester_pm = pm is not None and pm.user_id == current_user.user_id

    if not is_requester_pm and current_user.user_type != UserLevel.ADMIN:
        if await project_repo.get_project_member(db, project_id, current_user.user_id):
            raise ForbiddenError("프로젝트 PM 또는 회사 관리자만 할 수 있습니다.")
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    target = await user_repo.get_active_user_by_id(db, user_id)
    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    # 비밀번호를 아직 정하지 않은(초대 상태) 직원은 로그인할 수 없어 PM이 될 수 없음
    if target.status == UserStatus.INVITED:
        raise AppError("비밀번호를 설정하지 않은 직원은 PM으로 지정할 수 없습니다.")

    # PM은 프로젝트를 만들 수 있는 권한(MANAGER·ADMIN)이 있는 직원만
    if target.user_type not in PROJECT_CREATOR_LEVELS:
        raise ForbiddenError("MANAGER 또는 ADMIN 권한 직원만 PM으로 지정할 수 있습니다.")

    if pm is not None and pm.user_id == target.user_id:
        raise ConflictError("이미 프로젝트 PM입니다.")

    member = await project_repo.get_project_member(db, project_id, target.user_id)

    if member is not None and member.role == ProjectMemberRole.PL:
        await project_repo.lock_project_team(db, member.project_team_id)

    if (
        member is not None
        and member.role == ProjectMemberRole.PL
        and await project_repo.count_team_pls(db, member.project_team_id) <= 1
    ):
        raise AppError("팀의 마지막 PL은 PM으로 지정할 수 없습니다. 다른 PL을 먼저 지정해주세요.")

    # 프로젝트당 PM 1명 유니크 인덱스 때문에 기존 PM을 먼저 제외
    if pm is not None:
        pm.is_deleted = YN.Y
        await db.flush()

    if member is not None:
        member.project_team_id = None
        member.role = ProjectMemberRole.PM
        await db.flush()
    else:
        await project_repo.delete_pending_invitations(db, project_id, target.user_id)
        [member] = await _save_members(
            db,
            project_id,
            [
                ProjectMember(
                    project_id=project_id,
                    project_team_id=None,
                    user_id=target.user_id,
                    role=ProjectMemberRole.PM,
                )
            ],
        )

    return _to_member_detail(member, target)


# 프로젝트 멤버 목록 조회: 프로젝트 멤버만 가능
async def get_project_members(
    db: AsyncSession, current_user: User, project_id: int
) -> list[ProjectMemberDetail]:
    await get_my_project(db, current_user, project_id)
    rows = await project_repo.get_project_members_with_users(db, project_id)

    return [_to_member_detail(member, user) for member, user in rows]


# 프로젝트 멤버 역할 변경 (PL 권한 부여·해제)
# PM: 모든 팀 멤버 / PL: 자기 팀 멤버. PM 멤버는 변경 불가
# 팀에 PL이 1명만 남으면 그 PL은 MEMBER로 내릴 수 없음
async def update_project_member(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    project_member_id: int,
    body: ProjectMemberUpdateRequest,
) -> ProjectMemberDetail:
    _, requester = await get_my_project(db, current_user, project_id)

    if requester.role == ProjectMemberRole.MEMBER:
        raise ForbiddenError("프로젝트 멤버를 변경할 권한이 없습니다.")

    member = await project_repo.get_project_member_by_id(
        db, project_id, project_member_id
    )
    if member is None:
        raise NotFoundError("프로젝트 멤버를 찾을 수 없습니다.")

    if member.role == ProjectMemberRole.PM:
        raise ForbiddenError("PM 멤버는 변경할 수 없습니다.")

    if (
        requester.role == ProjectMemberRole.PL
        and member.project_team_id != requester.project_team_id
    ):
        raise ForbiddenError("자기 팀 멤버만 변경할 수 있습니다.")

    # 동시에 같은 팀 PL을 내리는 요청이 모두 통과하지 않도록 팀을 잠근 뒤 PL 수 확인
    await project_repo.lock_project_team(db, member.project_team_id)

    if (
        member.role == ProjectMemberRole.PL
        and body.role == ProjectMemberRole.MEMBER
        and await project_repo.count_team_pls(db, member.project_team_id) <= 1
    ):
        raise AppError("팀에는 PL이 1명 이상 있어야 합니다.")

    user = await user_repo.get_active_user_by_id(db, member.user_id)
    if user is None:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    member.role = body.role
    await db.flush()

    return _to_member_detail(member, user)


# 프로젝트 멤버 삭제(소프트 삭제): PM(모든 팀), PL(자기 팀)만 가능
# PM은 삭제 불가(재지정 먼저), 팀의 마지막 PL도 삭제 불가
async def delete_project_member(
    db: AsyncSession, current_user: User, project_id: int, project_member_id: int
) -> None:
    _, requester = await get_my_project(db, current_user, project_id)

    if requester.role == ProjectMemberRole.MEMBER:
        raise ForbiddenError("프로젝트 멤버를 삭제할 권한이 없습니다.")

    member = await project_repo.get_project_member_by_id(
        db, project_id, project_member_id
    )
    if member is None:
        raise NotFoundError("프로젝트 멤버를 찾을 수 없습니다.")

    if member.role == ProjectMemberRole.PM:
        raise ForbiddenError("PM은 삭제할 수 없습니다. 다른 사람을 PM으로 먼저 지정해주세요.")

    if (
        requester.role == ProjectMemberRole.PL
        and member.project_team_id != requester.project_team_id
    ):
        raise ForbiddenError("자기 팀 멤버만 삭제할 수 있습니다.")

    await project_repo.lock_project_team(db, member.project_team_id)

    if (
        member.role == ProjectMemberRole.PL
        and await project_repo.count_team_pls(db, member.project_team_id) <= 1
    ):
        raise AppError("팀에는 PL이 1명 이상 있어야 합니다.")

    member.is_deleted = YN.Y
    # 이 프로젝트에서 받은 대기 중 초대도 지움 (빠진 사람이 옛 초대로 다시 참여하지 않게)
    await project_repo.delete_pending_invitations(db, project_id, member.user_id)
    await db.flush()


# 프로젝트 팀 목록 조회: 프로젝트 멤버만 가능
async def get_project_teams(
    db: AsyncSession, current_user: User, project_id: int
) -> list[ProjectTeamResponse]:
    await get_my_project(db, current_user, project_id)

    return await _get_team_responses(db, project_id)


# 팀 정보 수정: PM(모든 팀), 그 팀 PL만 가능. 이름·설명·키워드 중 보낸 항목만 변경
async def update_project_team(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    project_team_id: int,
    body: ProjectTeamUpdateRequest,
) -> ProjectTeamResponse:
    _, requester = await get_my_project(db, current_user, project_id)

    team = await project_repo.get_project_team(db, project_id, project_team_id)
    if team is None:
        raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")

    if not is_pm(requester) and not (
        requester.role == ProjectMemberRole.PL
        and requester.project_team_id == team.project_team_id
    ):
        raise ForbiddenError("PM 또는 그 팀의 PL만 팀 정보를 수정할 수 있습니다.")

    fields = body.model_fields_set

    if (
        "name" in fields
        and body.name != team.name
        and await project_repo.team_name_exists(
            db, project_id, body.name, exclude_team_id=team.project_team_id
        )
    ):
        raise ConflictError("이미 존재하는 팀 이름입니다.")

    if "name" in fields:
        team.name = body.name
    if "description" in fields:
        team.description = body.description
    if "keywords" in fields:
        team.keywords = body.keywords

    try:
        await db.flush()
    except IntegrityError:
        raise ConflictError("이미 존재하는 팀 이름입니다.") from None

    return await _get_team_response(db, project_id, team.project_team_id)


# 팀 삭제(소프트 삭제): PM만 가능. 팀의 PL·멤버도 함께 삭제하고 대기 중 멤버 초대는 취소
async def delete_project_team(
    db: AsyncSession, current_user: User, project_id: int, project_team_id: int
) -> None:
    await _get_pm_project(db, current_user, project_id)

    team = await project_repo.get_project_team(db, project_id, project_team_id)
    if team is None:
        raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")

    await project_repo.soft_delete_team_members(db, team.project_team_id)
    await project_repo.delete_team_pending_invitations(db, team.project_team_id)
    team.is_deleted = YN.Y
    await db.flush()


# PL 초대: PM만 가능. 같은 회사 재직자 중 프로젝트 멤버가 아니고
# 대기 중 초대가 없는 사람
async def invite_pls(
    db: AsyncSession, current_user: User, project_id: int, user_ids: list[int]
) -> list[InvitationResponse]:
    project, _ = await _get_pm_project(db, current_user, project_id)
    _ensure_project_open(project)
    targets = await _get_invitable_users(db, current_user, project_id, user_ids)

    invitations = await _create_invitations(
        db, current_user, project_id, InvitationKind.PL, None, targets
    )

    for target in targets:
        await _send_invitation_mail(
            mailer.send_project_invitation(
                target.email, project.name, current_user.name
            ),
            target.email,
        )

    return await _get_invitation_responses(
        db, current_user, invitation_ids=[i.invitation_id for i in invitations]
    )


# 프로젝트 초대 목록 조회: PM은 PL 초대·멤버 초대 모두, PL은 자기 팀 멤버 초대만
async def get_project_invitations(
    db: AsyncSession, current_user: User, project_id: int
) -> list[InvitationResponse]:
    _, member = await get_my_project(db, current_user, project_id)

    if is_pm(member):
        return await _get_invitation_responses(db, current_user, project_id=project_id)

    if member.role != ProjectMemberRole.PL:
        raise ForbiddenError("프로젝트 PM 또는 PL만 볼 수 있습니다.")

    invitations = await _get_invitation_responses(
        db, current_user, project_id=project_id
    )
    return [
        invitation
        for invitation in invitations
        if invitation.kind == InvitationKind.MEMBER
        and invitation.project_team_id == member.project_team_id
    ]


# 초대 취소: 대기 중 초대만. PM(모든 초대), PL(자기 팀 멤버 초대)만 가능
async def cancel_project_invitation(
    db: AsyncSession, current_user: User, project_id: int, invitation_id: int
) -> None:
    _, requester = await get_my_project(db, current_user, project_id)

    if requester.role == ProjectMemberRole.MEMBER:
        raise ForbiddenError("초대를 취소할 권한이 없습니다.")

    invitation = await project_repo.get_invitation_for_update(db, invitation_id)
    if invitation is None or invitation.project_id != project_id:
        raise NotFoundError("초대를 찾을 수 없습니다.")

    if not is_pm(requester) and not (
        invitation.kind == InvitationKind.MEMBER
        and invitation.project_team_id == requester.project_team_id
    ):
        raise ForbiddenError("자기 팀 멤버 초대만 취소할 수 있습니다.")

    if invitation.accepted_at is not None:
        raise ConflictError("이미 수락한 초대입니다.")

    await project_repo.delete_invitation(db, invitation)


# 초대 거절: 초대받은 본인만, 대기 중 초대만 가능
async def decline_invitation(
    db: AsyncSession, current_user: User, invitation_id: int
) -> None:
    invitation = await project_repo.get_invitation_for_update(db, invitation_id)

    if invitation is None or invitation.user_id != current_user.user_id:
        raise NotFoundError("초대를 찾을 수 없습니다.")

    if invitation.accepted_at is not None:
        raise ConflictError("이미 수락한 초대입니다.")

    await project_repo.delete_invitation(db, invitation)


# 내가 받은 대기 중 초대 목록 조회
# PL 초대에는 팀 생성 폼의 팀원 후보에서 뺄 사람(excluded_user_ids)을 함께 내려줌
async def get_my_invitations(
    db: AsyncSession, current_user: User
) -> list[InvitationResponse]:
    if current_user.company_id is None:
        return []

    invitations = await _get_invitation_responses(
        db, current_user, user_id=current_user.user_id
    )
    pl_project_ids = [i.project_id for i in invitations if i.kind == InvitationKind.PL]

    if pl_project_ids:
        uninvitable = await project_repo.get_uninvitable_user_ids(db, pl_project_ids)

        for invitation in invitations:
            if invitation.kind == InvitationKind.PL:
                invitation.excluded_user_ids = sorted(
                    uninvitable.get(invitation.project_id, set())
                )

    return invitations


# 초대 수락: 초대받은 본인만 가능
# PL 초대: 팀 생성 폼으로 팀을 만들고 본인을 그 팀 PL로 등록,
#          고른 팀원에게 멤버 초대 발송
# 멤버 초대: 초대한 팀에 MEMBER로 참여 (body 없음)
async def accept_invitation(
    db: AsyncSession,
    current_user: User,
    invitation_id: int,
    body: ProjectTeamCreateRequest | None,
) -> ProjectTeamResponse:
    invitation = await project_repo.get_invitation_for_update(db, invitation_id)

    if (
        invitation is None
        or invitation.user_id != current_user.user_id
        or current_user.company_id is None
    ):
        raise NotFoundError("초대를 찾을 수 없습니다.")

    project = await project_repo.get_company_project(
        db, invitation.project_id, current_user.company_id
    )
    if project is None:
        raise NotFoundError("초대를 찾을 수 없습니다.")

    if invitation.accepted_at is not None:
        raise ConflictError("이미 수락한 초대입니다.")

    _ensure_project_open(project)

    if await project_repo.get_project_member(
        db, project.project_id, current_user.user_id
    ):
        raise ConflictError("이미 프로젝트 멤버입니다.")

    if invitation.kind == InvitationKind.MEMBER:
        await _save_members(
            db,
            project.project_id,
            [
                ProjectMember(
                    project_id=project.project_id,
                    project_team_id=invitation.project_team_id,
                    user_id=current_user.user_id,
                    role=ProjectMemberRole.MEMBER,
                )
            ],
        )
        invitation.accepted_at = datetime.now(UTC)
        await db.flush()

        return await _get_team_response(
            db, project.project_id, invitation.project_team_id
        )

    if body is None:
        raise AppError("팀 이름과 키워드를 입력해주세요.")

    if await project_repo.team_name_exists(db, project.project_id, body.name):
        raise ConflictError("이미 존재하는 팀 이름입니다.")

    if current_user.user_id in body.member_user_ids:
        raise AppError("본인은 팀원으로 초대할 수 없습니다.")

    members = (
        await _get_invitable_users(
            db, current_user, project.project_id, body.member_user_ids
        )
        if body.member_user_ids
        else []
    )

    try:
        team = await project_repo.create_project_team(
            db, project.project_id, body.name, body.description, body.keywords
        )
        await _save_members(
            db,
            project.project_id,
            [
                ProjectMember(
                    project_id=project.project_id,
                    project_team_id=team.project_team_id,
                    user_id=current_user.user_id,
                    role=ProjectMemberRole.PL,
                )
            ],
        )
    except IntegrityError:
        raise ConflictError("이미 존재하는 팀이거나 프로젝트 멤버입니다.") from None

    invitation.project_team_id = team.project_team_id
    invitation.accepted_at = datetime.now(UTC)
    await db.flush()

    await _create_invitations(
        db,
        current_user,
        project.project_id,
        InvitationKind.MEMBER,
        team.project_team_id,
        members,
    )

    for member in members:
        await _send_invitation_mail(
            mailer.send_team_invitation(
                member.email, project.name, team.name, current_user.name
            ),
            member.email,
        )

    return await _get_team_response(db, project.project_id, team.project_team_id)


# 초대할 수 있는 사용자 조회: 같은 회사 재직자, 프로젝트 멤버 아님, 대기 중 초대 없음
async def _get_invitable_users(
    db: AsyncSession, current_user: User, project_id: int, user_ids: list[int]
) -> list[User]:
    targets = await user_repo.get_active_users_by_ids(db, user_ids)

    if len(targets) != len(user_ids) or any(
        target.company_id != current_user.company_id for target in targets
    ):
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if await project_repo.get_existing_member_user_ids(db, project_id, user_ids):
        raise ConflictError("이미 프로젝트 멤버인 사용자가 포함되어 있습니다.")

    if await project_repo.get_pending_invitation_user_ids(db, project_id, user_ids):
        raise ConflictError("이미 초대한 사용자가 포함되어 있습니다.")

    return targets


async def _create_invitations(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    kind: InvitationKind,
    project_team_id: int | None,
    targets: list[User],
) -> list[ProjectInvitation]:
    try:
        return await project_repo.create_invitations(
            db,
            [
                ProjectInvitation(
                    project_id=project_id,
                    kind=kind,
                    user_id=target.user_id,
                    invited_by=current_user.user_id,
                    project_team_id=project_team_id,
                )
                for target in targets
            ],
        )
    except IntegrityError:
        raise ConflictError("이미 초대한 사용자가 포함되어 있습니다.") from None


# 초대 메일은 실패해도 초대는 남김 (초대받은 사람이 내 초대 목록에서 수락 가능)
async def _send_invitation_mail(send: Awaitable[None], email: str) -> None:
    try:
        await send
    except ServiceUnavailableError:
        logger.warning("초대 메일 발송 실패: %s", email)


async def _get_invitation_responses(
    db: AsyncSession, current_user: User, **filters
) -> list[InvitationResponse]:
    rows = await project_repo.get_invitation_rows(
        db, current_user.company_id, **filters
    )

    return [
        InvitationResponse(
            invitation_id=invitation.invitation_id,
            kind=invitation.kind,
            status="PENDING" if invitation.accepted_at is None else "ACCEPTED",
            project_id=invitation.project_id,
            project_name=project_name,
            project_team_id=invitation.project_team_id,
            team_name=team_name,
            invited_by=inviter_name,
            invitee_user_id=invitee.user_id,
            invitee_name=invitee.name,
            created_at=invitation.created_at,
        )
        for invitation, project_name, team_name, inviter_name, invitee in rows
    ]


# PM 판정: 프로젝트 멤버 역할이 PM
def is_pm(member: ProjectMember | None) -> bool:
    return member is not None and member.role == ProjectMemberRole.PM


# 문서를 올릴 수 있는지 판정 (project_team_id는 문서의 팀, PM이 올린 새 문서는 None)
# PM: 팀 없이 올리거나 모든 팀 문서의 새 버전 제출 가능 / 그 외: 자기 팀 문서만
# 팀이 이 프로젝트 소속인지는 호출하는 쪽에서 따로 확인
def can_upload(
    project: Project, member: ProjectMember, project_team_id: int | None
) -> bool:
    if member.is_deleted == YN.Y or member.project_id != project.project_id:
        return False

    if is_pm(member):
        return True

    return project_team_id is not None and member.project_team_id == project_team_id


# 제출자의 승인 요청을 받을 수 있는지 판정
# PM: 누구의 문서든 승인 가능, PM 본인 제출은 자기 승인
# PL: 같은 팀 제출자의 문서 승인 가능, PL 본인 제출은 자기 승인
def can_approve(
    project: Project, approver: ProjectMember, submitter: ProjectMember
) -> bool:
    if (
        approver.is_deleted == YN.Y
        or approver.project_id != project.project_id
        or submitter.project_id != project.project_id
    ):
        return False

    if is_pm(approver):
        return True

    return (
        approver.role == ProjectMemberRole.PL
        and submitter.project_team_id is not None
        and approver.project_team_id == submitter.project_team_id
    )


# 승인권자 후보 조회: 로그인 사용자가 문서를 제출할 때 고를 수 있는 승인권자
# PM·PL 본인 제출은 자기 승인이라 후보 없이 self_approval=True
# MEMBER: 내 팀 PL + PM
async def get_approver_candidates(
    db: AsyncSession, current_user: User, project_id: int
) -> ApproverListResponse:
    _, member = await get_my_project(db, current_user, project_id)

    if member.role != ProjectMemberRole.MEMBER:
        return ApproverListResponse(self_approval=True, approvers=[])

    rows = await project_repo.get_approver_candidates(
        db, project_id, member.project_team_id
    )

    return ApproverListResponse(
        self_approval=False,
        approvers=[
            ApproverItem(
                project_member_id=candidate.project_member_id,
                project_team_id=candidate.project_team_id,
                user_id=user.user_id,
                name=user.name,
                email=user.email,
                is_pm=is_pm(candidate),
            )
            for candidate, user in rows
        ],
    )


# 프로젝트 팀 목록 응답 (팀별 PL 목록 포함)
async def _get_team_responses(
    db: AsyncSession, project_id: int
) -> list[ProjectTeamResponse]:
    rows = await project_repo.get_project_teams_with_counts(db, project_id)
    pls: dict[int, list[ProjectTeamPL]] = {}

    for member, user in await project_repo.get_project_pls_with_users(db, project_id):
        pls.setdefault(member.project_team_id, []).append(
            ProjectTeamPL(user_id=user.user_id, name=user.name)
        )

    return [
        ProjectTeamResponse(
            project_team_id=team.project_team_id,
            project_id=team.project_id,
            name=team.name,
            description=team.description,
            keywords=team.keywords,
            pls=pls.get(team.project_team_id, []),
            member_count=count,
        )
        for team, count in rows
    ]


async def _get_team_response(
    db: AsyncSession, project_id: int, project_team_id: int
) -> ProjectTeamResponse:
    teams = await _get_team_responses(db, project_id)

    return next(team for team in teams if team.project_team_id == project_team_id)


def _to_member_detail(member: ProjectMember, user: User) -> ProjectMemberDetail:
    return ProjectMemberDetail(
        project_member_id=member.project_member_id,
        project_team_id=member.project_team_id,
        user_id=user.user_id,
        name=user.name,
        email=user.email,
        role=member.role,
    )
