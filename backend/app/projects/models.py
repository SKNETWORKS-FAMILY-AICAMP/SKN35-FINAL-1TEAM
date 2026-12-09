import enum
from datetime import datetime

from app.core.enums import YN
from app.db.base import Base
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    Enum,
    FetchedValue,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column


class ProjectStatus(str, enum.Enum):
    START = "START"
    END = "END"


class ProjectMemberRole(str, enum.Enum):
    PM = "PM"
    PL = "PL"
    MEMBER = "MEMBER"


class InvitationKind(str, enum.Enum):
    PL = "PL"
    MEMBER = "MEMBER"


class Project(Base):
    __tablename__ = "project"
    __mapper_args__ = {"eager_defaults": True}

    project_id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.company_id"))
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus, name="project_status"),
        default=ProjectStatus.START,
        server_default=ProjectStatus.START.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        server_onupdate=FetchedValue(),
    )


class ProjectTeam(Base):
    __tablename__ = "project_team"
    __table_args__ = (
        # 같은 프로젝트 안에서 팀 이름 중복 불가 (삭제된 팀 제외)
        Index(
            "uq_project_team_project_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("is_deleted = 'N'"),
        ),
    )

    project_team_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id"))
    name: Mapped[str] = mapped_column(String(50))
    # 팀 설명·키워드 (LLM 영향 판정 근거)
    description: Mapped[str | None] = mapped_column(Text)
    keywords: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    # 팀 삭제는 소프트 삭제 (문서 버전·초대가 팀을 참조)
    is_deleted: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )


class ProjectMember(Base):
    __tablename__ = "project_member"
    __table_args__ = (
        UniqueConstraint("project_id", "user_id"),
        # PM이 아니면 팀 필수
        CheckConstraint(
            "role = 'PM' OR project_team_id IS NOT NULL",
            name="ck_project_member_team_required",
        ),
        # PM은 팀 소속 없음
        CheckConstraint(
            "role <> 'PM' OR project_team_id IS NULL",
            name="ck_project_member_pm_no_team",
        ),
        # 프로젝트당 PM 1명 (삭제된 멤버 제외)
        Index(
            "uq_project_member_pm",
            "project_id",
            unique=True,
            postgresql_where=text("role = 'PM' AND is_deleted = 'N'"),
        ),
    )

    project_member_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id"))
    project_team_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_team.project_team_id")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("user.user_id"))
    role: Mapped[ProjectMemberRole] = mapped_column(
        Enum(ProjectMemberRole, name="project_member_role"),
        default=ProjectMemberRole.MEMBER,
        server_default=ProjectMemberRole.MEMBER.value,
    )
    # 멤버 삭제는 소프트 삭제 (문서 버전·승인·알림이 멤버를 참조)
    is_deleted: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )


# PL 초대: PM이 같은 회사 직원을 PL로 초대, 수락하면서 팀 생성
# 멤버 초대: PL이 팀을 만들면서 고른 팀원 초대, 수락하면 그 팀 MEMBER로 참여
class ProjectInvitation(Base):
    __tablename__ = "project_invitation"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        # MEMBER 초대는 팀이 정해져 있고, PL 초대는 수락했을 때만 팀이 있음
        CheckConstraint(
            "(kind = 'MEMBER' AND project_team_id IS NOT NULL)"
            " OR (kind = 'PL' AND (accepted_at IS NULL) = (project_team_id IS NULL))",
            name="ck_project_invitation_team",
        ),
        # 대기 중 초대는 (프로젝트, 사용자)당 1건
        Index(
            "uq_project_invitation_pending",
            "project_id",
            "user_id",
            unique=True,
            postgresql_where=text("accepted_at IS NULL"),
        ),
    )

    invitation_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id"))
    kind: Mapped[InvitationKind] = mapped_column(
        Enum(InvitationKind, name="invitation_kind")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("user.user_id"))
    invited_by: Mapped[int] = mapped_column(ForeignKey("user.user_id"))
    project_team_id: Mapped[int | None] = mapped_column(
        ForeignKey("project_team.project_team_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
