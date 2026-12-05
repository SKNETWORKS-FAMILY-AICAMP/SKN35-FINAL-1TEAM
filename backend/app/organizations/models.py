import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import YN
from app.db.base import Base


class UserLevel(str, enum.Enum):
    LIMITED = "LIMITED"
    MANAGER = "MANAGER"
    ADMIN = "ADMIN"


# INVITED: 관리자가 엑셀로 등록했고 아직 비밀번호를 정하지 않음 / ACTIVE: 로그인 가능
class UserStatus(str, enum.Enum):
    INVITED = "INVITED"
    ACTIVE = "ACTIVE"


class Company(Base):
    __tablename__ = "company"

    company_id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(50))
    email_domain: Mapped[str] = mapped_column(String(255), unique=True)


class Department(Base):
    __tablename__ = "department"
    __table_args__ = (UniqueConstraint("company_id", "name"),)

    dept_id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.company_id"))
    name: Mapped[str] = mapped_column(String(50))
    description: Mapped[str | None] = mapped_column(Text)
    is_deleted: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )


class User(Base):
    __tablename__ = "user"
    __table_args__ = (
        # 활성 계정은 비밀번호 필수 (초대 상태만 비밀번호 없음)
        CheckConstraint(
            "status = 'INVITED' OR password_hash IS NOT NULL",
            name="ck_user_active_password",
        ),
    )

    user_id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.company_id"))
    dept_id: Mapped[int | None] = mapped_column(ForeignKey("department.dept_id"))
    name: Mapped[str] = mapped_column(String(50))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[UserStatus] = mapped_column(
        Enum(UserStatus, name="user_status"),
        default=UserStatus.ACTIVE,
        server_default=UserStatus.ACTIVE.value,
    )

    refresh_token: Mapped[str | None] = mapped_column(String(255))
    user_type: Mapped[UserLevel] = mapped_column(
        Enum(UserLevel, name="user_level"),
        default=UserLevel.LIMITED,
        server_default=UserLevel.LIMITED.value,
    )
    is_deleted: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
