from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.enums import YN
from app.organizations.models import User
from app.projects.models import (
    Project,
    ProjectInvitation,
    ProjectMember,
    ProjectMemberRole,
    ProjectTeam,
)


# 프로젝트 행 생성 후 반환
async def create_project(db: AsyncSession, company_id: int, name: str) -> Project:
    project = Project(company_id=company_id, name=name)
    db.add(project)
    await db.flush()
    return project


# 프로젝트 멤버 여러 행 생성 후 반환
async def create_project_members(
    db: AsyncSession, members: list[ProjectMember]
) -> list[ProjectMember]:
    db.add_all(members)
    await db.flush()
    return members


async def get_project_teams(db: AsyncSession, project_id: int) -> list[ProjectTeam]:
    result = await db.scalars(
        select(ProjectTeam).where(
            ProjectTeam.project_id == project_id,
            ProjectTeam.is_deleted == YN.N,
        )
    )
    return list(result)


# 해당 회사에 속한 프로젝트 조회
async def get_company_project(
    db: AsyncSession, project_id: int, company_id: int
) -> Project | None:
    return await db.scalar(
        select(Project).where(
            Project.project_id == project_id, Project.company_id == company_id
        )
    )


# 프로젝트에 속한 멤버 조회 (삭제된 멤버 제외)
async def get_project_member(
    db: AsyncSession, project_id: int, user_id: int
) -> ProjectMember | None:
    return await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
            ProjectMember.is_deleted == YN.N,
        )
    )


# 해당 프로젝트에 속한 멤버를 project_member_id로 조회 (삭제된 멤버 제외)
async def get_project_member_by_id(
    db: AsyncSession, project_id: int, project_member_id: int
) -> ProjectMember | None:
    return await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.project_member_id == project_member_id,
            ProjectMember.is_deleted == YN.N,
        )
    )


# 해당 프로젝트에 속한 멤버를 project_member_id로 조회 (삭제된 멤버 포함)
# 이미 제출된 승인 요청의 제출자 확인용. 제출자가 빠져도 승인권자가 승인·반려할 수 있어야 한다 (N1)
async def get_project_member_by_id_including_deleted(
    db: AsyncSession, project_id: int, project_member_id: int
) -> ProjectMember | None:
    return await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.project_member_id == project_member_id,
        )
    )


# 프로젝트의 PM 멤버 조회
async def get_pm_member(db: AsyncSession, project_id: int) -> ProjectMember | None:
    return await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.role == ProjectMemberRole.PM,
            ProjectMember.is_deleted == YN.N,
        )
    )


# 전달한 사용자 중 이미 프로젝트 멤버인 user_id 조회 (삭제된 멤버 제외)
async def get_existing_member_user_ids(
    db: AsyncSession, project_id: int, user_ids: list[int]
) -> set[int]:
    result = await db.scalars(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id.in_(user_ids),
            ProjectMember.is_deleted == YN.N,
        )
    )
    return set(result)


# 전달한 사용자 중 삭제된 멤버 행 조회 (다시 참여하면 이 행을 복구)
async def get_deleted_members_by_user_ids(
    db: AsyncSession, project_id: int, user_ids: list[int]
) -> dict[int, ProjectMember]:
    result = await db.scalars(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id.in_(user_ids),
            ProjectMember.is_deleted == YN.Y,
        )
    )
    return {member.user_id: member for member in result}


# 사용자가 멤버인 회사 프로젝트와 멤버 역할 조회 (최신순)
async def get_user_projects(
    db: AsyncSession, user_id: int, company_id: int
) -> list[tuple[Project, ProjectMemberRole]]:
    result = await db.execute(
        select(Project, ProjectMember.role)
        .join(ProjectMember, ProjectMember.project_id == Project.project_id)
        .where(
            Project.company_id == company_id,
            ProjectMember.user_id == user_id,
            ProjectMember.is_deleted == YN.N,
        )
        .order_by(Project.created_at.desc(), Project.project_id.desc())
    )
    return [(project, role) for project, role in result.all()]


# 전달한 팀 중 해당 프로젝트에 속한 팀 조회 (삭제된 팀 제외)
async def get_project_teams_by_ids(
    db: AsyncSession, project_id: int, project_team_ids: list[int]
) -> list[ProjectTeam]:
    result = await db.scalars(
        select(ProjectTeam).where(
            ProjectTeam.project_id == project_id,
            ProjectTeam.project_team_id.in_(project_team_ids),
            ProjectTeam.is_deleted == YN.N,
        )
    )
    return list(result)


# 프로젝트 팀 행 생성 후 반환
async def create_project_team(
    db: AsyncSession,
    project_id: int,
    name: str,
    description: str | None,
    keywords: list[str],
) -> ProjectTeam:
    team = ProjectTeam(
        project_id=project_id, name=name, description=description, keywords=keywords
    )
    db.add(team)
    await db.flush()  # project_team_id를 받아오기 위해
    return team


# 프로젝트에 같은 이름의 팀이 있는지 확인 (exclude_team_id: 수정 중인 팀 제외, 삭제된 팀 제외)
async def team_name_exists(
    db: AsyncSession,
    project_id: int,
    name: str,
    exclude_team_id: int | None = None,
) -> bool:
    condition = exists().where(
        ProjectTeam.project_id == project_id,
        ProjectTeam.name == name,
        ProjectTeam.is_deleted == YN.N,
    )
    if exclude_team_id is not None:
        condition = condition.where(ProjectTeam.project_team_id != exclude_team_id)

    return await db.scalar(select(condition))


# 프로젝트 팀과 팀원 수 조회 (삭제된 팀 제외)
async def get_project_teams_with_counts(
    db: AsyncSession, project_id: int
) -> list[tuple[ProjectTeam, int]]:
    member_count = (
        select(func.count(ProjectMember.project_member_id))
        .where(
            ProjectMember.project_team_id == ProjectTeam.project_team_id,
            ProjectMember.is_deleted == YN.N,
        )
        .correlate(ProjectTeam)
        .scalar_subquery()
    )
    result = await db.execute(
        select(ProjectTeam, member_count)
        .where(ProjectTeam.project_id == project_id, ProjectTeam.is_deleted == YN.N)
        .order_by(ProjectTeam.project_team_id)
    )
    return [(team, count) for team, count in result.all()]


# 프로젝트 팀들의 재직 PL과 사용자 정보 조회
async def get_project_pls_with_users(
    db: AsyncSession, project_id: int
) -> list[tuple[ProjectMember, User]]:
    result = await db.execute(
        select(ProjectMember, User)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.role == ProjectMemberRole.PL,
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
        .order_by(ProjectMember.project_member_id)
    )
    return [(member, user) for member, user in result.all()]


# 팀 행을 잠금 (같은 팀의 PL 수 확인→변경을 순서대로 처리해 마지막 PL이 빠지지 않게 함)
async def lock_project_team(db: AsyncSession, project_team_id: int) -> None:
    await db.execute(
        select(ProjectTeam.project_team_id)
        .where(ProjectTeam.project_team_id == project_team_id)
        .with_for_update()
    )


# 팀의 PL 수 조회 (변경 전 확인용이면 lock_project_team을 먼저 호출)
async def count_team_pls(db: AsyncSession, project_team_id: int) -> int:
    return await db.scalar(
        select(func.count(ProjectMember.project_member_id)).where(
            ProjectMember.project_team_id == project_team_id,
            ProjectMember.role == ProjectMemberRole.PL,
            ProjectMember.is_deleted == YN.N,
        )
    )


# 승인권자 후보 조회: PM + 팀의 PL, 재직자만 (PM 먼저)
async def get_approver_candidates(
    db: AsyncSession, project_id: int, project_team_id: int
) -> list[tuple[ProjectMember, User]]:
    is_pm = ProjectMember.role == ProjectMemberRole.PM
    result = await db.execute(
        select(ProjectMember, User)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
            or_(
                is_pm,
                (ProjectMember.project_team_id == project_team_id)
                & (ProjectMember.role == ProjectMemberRole.PL),
            ),
        )
        .order_by(is_pm.desc(), ProjectMember.project_member_id)
    )
    return [(member, user) for member, user in result.all()]


# 프로젝트의 재직 멤버와 사용자 정보 조회
async def get_project_members_with_users(
    db: AsyncSession, project_id: int
) -> list[tuple[ProjectMember, User]]:
    result = await db.execute(
        select(ProjectMember, User)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
        .order_by(ProjectMember.project_member_id)
    )
    return [(member, user) for member, user in result.all()]


# 초대 여러 행 생성 후 반환
async def create_invitations(
    db: AsyncSession, invitations: list[ProjectInvitation]
) -> list[ProjectInvitation]:
    db.add_all(invitations)
    await db.flush()
    return invitations


# 전달한 사용자 중 이 프로젝트에 대기 중인 초대가 있는 user_id 조회
async def get_pending_invitation_user_ids(
    db: AsyncSession, project_id: int, user_ids: list[int]
) -> set[int]:
    result = await db.scalars(
        select(ProjectInvitation.user_id).where(
            ProjectInvitation.project_id == project_id,
            ProjectInvitation.user_id.in_(user_ids),
            ProjectInvitation.accepted_at.is_(None),
        )
    )
    return set(result)


# 초대와 프로젝트 이름, 팀 이름, 초대한 사람·받은 사람 조회 (최신순)
# project_id: 그 프로젝트의 초대 / user_id: 그 사용자가 받은 대기 중 초대
# invitation_ids: 그 초대만
async def get_invitation_rows(
    db: AsyncSession,
    company_id: int,
    *,
    project_id: int | None = None,
    user_id: int | None = None,
    invitation_ids: list[int] | None = None,
) -> list[tuple[ProjectInvitation, str, str | None, str, User]]:
    inviter = aliased(User)
    invitee = aliased(User)
    query = (
        select(ProjectInvitation, Project.name, ProjectTeam.name, inviter.name, invitee)
        .join(Project, Project.project_id == ProjectInvitation.project_id)
        .outerjoin(
            ProjectTeam,
            ProjectTeam.project_team_id == ProjectInvitation.project_team_id,
        )
        .join(inviter, inviter.user_id == ProjectInvitation.invited_by)
        .join(invitee, invitee.user_id == ProjectInvitation.user_id)
        .where(Project.company_id == company_id)
    )

    if project_id is not None:
        query = query.where(ProjectInvitation.project_id == project_id)
    if user_id is not None:
        query = query.where(
            ProjectInvitation.user_id == user_id,
            ProjectInvitation.accepted_at.is_(None),
        )
    if invitation_ids is not None:
        query = query.where(ProjectInvitation.invitation_id.in_(invitation_ids))

    result = await db.execute(query.order_by(ProjectInvitation.invitation_id.desc()))
    return [tuple(row) for row in result.all()]


# 프로젝트별로 팀원 초대가 안 되는 user_id 조회 (프로젝트 멤버 + 대기 중 초대 대상)
async def get_uninvitable_user_ids(
    db: AsyncSession, project_ids: list[int]
) -> dict[int, set[int]]:
    members = select(ProjectMember.project_id, ProjectMember.user_id).where(
        ProjectMember.project_id.in_(project_ids),
        ProjectMember.is_deleted == YN.N,
    )
    pending = select(ProjectInvitation.project_id, ProjectInvitation.user_id).where(
        ProjectInvitation.project_id.in_(project_ids),
        ProjectInvitation.accepted_at.is_(None),
    )
    result: dict[int, set[int]] = {}

    for project_id, user_id in (await db.execute(members.union(pending))).all():
        result.setdefault(project_id, set()).add(user_id)

    return result


# 초대를 잠그고 조회 (동시 수락 방지)
async def get_invitation_for_update(
    db: AsyncSession, invitation_id: int
) -> ProjectInvitation | None:
    return await db.scalar(
        select(ProjectInvitation)
        .where(ProjectInvitation.invitation_id == invitation_id)
        .with_for_update()
    )


# 프로젝트를 잠그고 조회 (동시 PM 변경 방지)
async def get_company_project_for_update(
    db: AsyncSession, project_id: int, company_id: int
) -> Project | None:
    return await db.scalar(
        select(Project)
        .where(Project.project_id == project_id, Project.company_id == company_id)
        .with_for_update()
    )


# 해당 프로젝트에 속한 팀 조회 (삭제된 팀 제외)
async def get_project_team(
    db: AsyncSession, project_id: int, project_team_id: int
) -> ProjectTeam | None:
    return await db.scalar(
        select(ProjectTeam).where(
            ProjectTeam.project_id == project_id,
            ProjectTeam.project_team_id == project_team_id,
            ProjectTeam.is_deleted == YN.N,
        )
    )


# 팀의 PL·멤버 전원 소프트 삭제
async def soft_delete_team_members(db: AsyncSession, project_team_id: int) -> None:
    await db.execute(
        update(ProjectMember)
        .where(
            ProjectMember.project_team_id == project_team_id,
            ProjectMember.is_deleted == YN.N,
        )
        .values(is_deleted=YN.Y)
    )


# 팀의 대기 중 멤버 초대 삭제
async def delete_team_pending_invitations(
    db: AsyncSession, project_team_id: int
) -> None:
    await db.execute(
        delete(ProjectInvitation).where(
            ProjectInvitation.project_team_id == project_team_id,
            ProjectInvitation.accepted_at.is_(None),
        )
    )


# 사용자의 이 프로젝트 대기 중 초대 삭제
async def delete_pending_invitations(
    db: AsyncSession, project_id: int, user_id: int
) -> None:
    await db.execute(
        delete(ProjectInvitation).where(
            ProjectInvitation.project_id == project_id,
            ProjectInvitation.user_id == user_id,
            ProjectInvitation.accepted_at.is_(None),
        )
    )


# 사용자가 속한 프로젝트 멤버 행 조회 (프로젝트 이름, 팀 이름 포함, PM은 팀 이름 None)
async def get_user_memberships(
    db: AsyncSession, user_id: int
) -> list[tuple[ProjectMember, str, str | None]]:
    result = await db.execute(
        select(ProjectMember, Project.name, ProjectTeam.name)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .outerjoin(
            ProjectTeam,
            ProjectTeam.project_team_id == ProjectMember.project_team_id,
        )
        .where(ProjectMember.user_id == user_id, ProjectMember.is_deleted == YN.N)
        .order_by(ProjectMember.project_member_id)
    )
    return [tuple(row) for row in result.all()]


# 사용자의 모든 프로젝트 멤버 행 소프트 삭제 (직원 삭제 시)
async def soft_delete_user_members(db: AsyncSession, user_id: int) -> None:
    await db.execute(
        update(ProjectMember)
        .where(ProjectMember.user_id == user_id, ProjectMember.is_deleted == YN.N)
        .values(is_deleted=YN.Y)
    )


# 사용자가 받은 대기 중 초대 전부 삭제 (직원 삭제 시)
async def delete_user_pending_invitations(db: AsyncSession, user_id: int) -> None:
    await db.execute(
        delete(ProjectInvitation).where(
            ProjectInvitation.user_id == user_id,
            ProjectInvitation.accepted_at.is_(None),
        )
    )


# 초대 행 삭제 (거절·취소)
async def delete_invitation(db: AsyncSession, invitation: ProjectInvitation) -> None:
    await db.delete(invitation)
    await db.flush()
