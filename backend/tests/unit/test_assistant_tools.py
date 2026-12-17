"""챗봇 DB 도구: 실제 SQL(SQLite)로 권한 필터·기간·빈 결과를 확인한다."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.assistant.tools import TOOLS, ToolArgs
from app.assistant.tools import base as tool_base
from app.assistant.tools.base import KST, MAX_ITEMS, build_result, resolve_period
from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
)
from app.db import models  # noqa: F401
from app.db.base import Base
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications.models import Notification
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam

NOW = datetime.now(UTC)
RECENT = NOW - timedelta(days=3)
OLD = NOW - timedelta(days=30)

# 사용자 → (project_member_id, 팀)
DEV = 11  # 개발팀 멤버
QA_PL = 22  # QA팀 PL
PM = 33  # 팀 없는 PM
QA = 55  # QA팀 멤버 (승인 요청 제출자)


class AsyncSessionAdapter:
    def __init__(self, session):
        self.session = session

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)


def _version(session, version_id, document_id, number, *, team, member, name, grade=DocumentGrade.PROJECT_PRIVATE,
             base=None, summary=(), targets=None):
    session.add(DocumentVersion(
        version_id=version_id, document_id=document_id, version_number=number, project_team_id=team,
        name=name, upload_user=member, document_grade=grade, base_version_id=base,
        summary=list(summary), analysis_changes=[{"항목": "무료배송", "이전 값": "5만", "이후 값": "7만"}],
        analysis_metadata={"notification_targets": targets} if targets else None,
    ))
    session.flush()


def _approval(session, approval_id, version_id, *, to, frm, status=ApprovalStatus.APPROVED, decided=RECENT,
              mode=ApprovalMode.NORMAL):
    session.add(DocumentApproval(
        approval_id=approval_id, version_id=version_id, to_user_id=to, from_user_id=frm, status=status,
        approval_mode=mode, is_self_approval=YN.Y if to == frm else YN.N,
        decided_at=None if status == ApprovalStatus.PENDING else decided, created_at=decided,
    ))
    session.flush()


@pytest.fixture
def database(sqlite_schema):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Company(company_id=1, email_domain="example.com"))
        session.flush()
        session.add_all([
            User(user_id=uid, company_id=1, name=f"사용자{uid}", email=f"{uid}@example.com", password_hash="x")
            for uid in (DEV, QA_PL, PM, QA)
        ])
        session.add_all([Project(project_id=1, company_id=1, name="쇼핑몰"),
                         Project(project_id=2, company_id=1, name="다른 프로젝트")])
        session.flush()
        session.add_all([ProjectTeam(project_team_id=1, project_id=1, name="개발"),
                         ProjectTeam(project_team_id=2, project_id=1, name="QA")])
        session.flush()
        session.add_all([
            ProjectMember(project_member_id=10, project_id=1, project_team_id=1, user_id=DEV, role=ProjectMemberRole.MEMBER),
            ProjectMember(project_member_id=20, project_id=1, project_team_id=2, user_id=QA_PL, role=ProjectMemberRole.PL),
            ProjectMember(project_member_id=30, project_id=1, project_team_id=None, user_id=PM, role=ProjectMemberRole.PM),
            ProjectMember(project_member_id=50, project_id=1, project_team_id=2, user_id=QA, role=ProjectMemberRole.MEMBER),
            ProjectMember(project_member_id=60, project_id=2, project_team_id=None, user_id=PM, role=ProjectMemberRole.PM),
        ])
        session.flush()
        targets = {"project_id": 1, "team_ids": [2], "summary": "무료배송 기준 5만 원 → 7만 원"}

        # 문서 1: 요구사항정의서 v1(오래전) → v2(최근, QA팀 영향)
        session.add(Document(document_id=1, project_id=1))
        session.flush()
        _version(session, 1, 1, 1, team=1, member=10, name="01_요구사항정의서.xlsx")
        _approval(session, 1, 1, to=30, frm=10, decided=OLD)
        _version(session, 2, 1, 2, team=1, member=10, name="01_요구사항정의서.xlsx", base=1,
                 summary=["무료배송 기준이 7만 원으로 바뀜"], targets=targets)
        _approval(session, 2, 2, to=30, frm=10)
        session.get(Document, 1).head_version_id = 2

        # 문서 2: 개발팀 '팀 내부' 문서 (QA·PM은 못 봄)
        session.add(Document(document_id=2, project_id=1, head_version_id=None))
        session.flush()
        _version(session, 3, 2, 1, team=1, member=10, name="개발 메모.docx", grade=DocumentGrade.TEAM_PRIVATE)
        _approval(session, 3, 3, to=10, frm=10)
        session.get(Document, 2).head_version_id = 3

        # 문서 3: 삭제된 문서
        session.add(Document(document_id=3, project_id=1, is_deleted=YN.Y))
        session.flush()
        _version(session, 4, 3, 1, team=1, member=10, name="삭제된 문서.docx", targets=targets)
        _approval(session, 4, 4, to=30, frm=10)
        session.get(Document, 3).head_version_id = 4

        # 문서 4: 다른 프로젝트
        session.add(Document(document_id=4, project_id=2))
        session.flush()
        _version(session, 5, 4, 1, team=None, member=60, name="다른 프로젝트 문서.docx")
        _approval(session, 5, 5, to=60, frm=60)
        session.get(Document, 4).head_version_id = 5

        # 문서 5: 경미한 변경 자동 반영
        session.add(Document(document_id=5, project_id=1))
        session.flush()
        _version(session, 6, 5, 1, team=2, member=50, name="QA 테스트 케이스.xlsx")
        _approval(session, 6, 6, to=50, frm=50, mode=ApprovalMode.MINOR)
        session.get(Document, 5).head_version_id = 6
        # 같은 문서의 승인 대기 v2 (QA 멤버 → QA PL)
        _version(session, 7, 5, None, team=2, member=50, name="QA 테스트 케이스.xlsx")
        _approval(session, 7, 7, to=20, frm=50, status=ApprovalStatus.PENDING)

        # 변경 알림: 요구사항정의서 v2 → QA PL(미응답·리마인드), QA 멤버(작업 필요), 삭제된 문서 → QA PL(미응답)
        session.add_all([
            Notification(notification_id=1, approval_id=2, project_id=1, to_user_id=20, from_user_id=10, title="변경",
                         type=NotificationType.DOCUMENT_CHANGE, created_at=RECENT, reminded_at=NOW),
            Notification(notification_id=2, approval_id=2, project_id=1, to_user_id=50, from_user_id=10, title="변경",
                         type=NotificationType.DOCUMENT_CHANGE, response="NEED_WORK", created_at=RECENT),
            Notification(notification_id=3, approval_id=4, project_id=1, to_user_id=20, from_user_id=10, title="변경",
                         type=NotificationType.DOCUMENT_CHANGE, created_at=RECENT),
        ])
        session.flush()
        yield AsyncSessionAdapter(session), session
    engine.dispose()


async def call(database, intent, user_id, team_id, **args):
    db, session = database
    user = session.get(User, user_id)
    return await TOOLS[intent](db, user, 1, team_id, ToolArgs(**args))


# ── 기간 계산 ──

def test_resolve_period_last_week_is_calendar_week_in_kst():
    wednesday = datetime(2026, 12, 16, 15, 0, tzinfo=KST)
    since, until, label = resolve_period(ToolArgs(period="last_week"), default_days=7, now=wednesday)
    assert (since, until, label) == (
        datetime(2026, 12, 7, tzinfo=KST), datetime(2026, 12, 14, tzinfo=KST), "지난주",
    )


def test_resolve_period_default_and_unbounded():
    now = datetime(2026, 12, 16, 15, 0, tzinfo=KST)
    assert resolve_period(ToolArgs(), default_days=7, now=now)[0] == now - timedelta(days=7)
    assert resolve_period(ToolArgs(), default_days=None, now=now)[:2] == (None, None)


def test_build_result_numbers_sources_and_truncates():
    lines = [(f"항목 {i}", {"doc": f"d{i}", "version": "v1", "section": ""}, {"i": i}) for i in range(12)]
    result = build_result(intro="12건", lines=lines, total=12, empty_text="없음")
    assert len(result.sources) == MAX_ITEMS
    assert "항목 0 [1]" in result.text and f"[{MAX_ITEMS}]" in result.text
    assert "외 2건" in result.text
    assert build_result(intro="", lines=[], total=0, empty_text="없음").empty is True


# ── my_todo ──

@pytest.mark.asyncio
async def test_my_todo_lists_unanswered_live_notifications_and_pending_approvals(database):
    result = await call(database, "my_todo", QA_PL, 2)
    kinds = [item["kind"] for item in result.items]
    assert kinds == ["approval_request", "change_notification"]
    assert result.items[1]["version_id"] == 2 and result.items[1]["reminded"] is True  # 삭제된 문서 알림은 빠짐
    assert result.sources[1] == {"doc": "01_요구사항정의서.xlsx", "version": "v2", "section": "변경 알림 · 리마인드"}


@pytest.mark.asyncio
async def test_my_todo_empty_when_all_answered(database):
    result = await call(database, "my_todo", QA, 2)  # 작업 필요로 응답했고 승인권자도 아님
    assert result.empty and result.sources == []


# ── find_head ──

@pytest.mark.asyncio
async def test_find_head_respects_team_private_and_flags_pending(database):
    qa = await call(database, "find_head", QA_PL, 2)
    names = {item["document"] for item in qa.items}
    assert names == {"01_요구사항정의서.xlsx", "QA 테스트 케이스.xlsx"}  # 개발팀 팀 내부·삭제·다른 프로젝트 제외
    assert next(i for i in qa.items if i["document"] == "QA 테스트 케이스.xlsx")["pending"] is True

    dev = await call(database, "find_head", DEV, 1, team="mine")
    assert {item["document"] for item in dev.items} == {"01_요구사항정의서.xlsx", "개발 메모.docx"}


@pytest.mark.asyncio
async def test_find_head_by_name(database):
    result = await call(database, "find_head", PM, None, document_name="요구사항정의서")
    assert [s["version"] for s in result.sources] == ["HEAD v2"]


# ── change_history ──

@pytest.mark.asyncio
async def test_change_history_recent_period_and_permissions(database):
    result = await call(database, "change_history", QA_PL, 2)
    versions = [(item["document"], item["version_number"]) for item in result.items]
    # 최근 7일: 요구사항정의서 v2, 경미 변경. 오래된 v1·팀 내부·삭제·다른 프로젝트 제외
    assert sorted(versions) == [("01_요구사항정의서.xlsx", 2), ("QA 테스트 케이스.xlsx", 1)]
    req = next(i for i in result.items if i["version_number"] == 2)
    assert req["base_version_number"] == 1 and req["summary"] == ["무료배송 기준이 7만 원으로 바뀜"]
    assert next(i for i in result.items if i["document"].startswith("QA"))["minor"] is True


@pytest.mark.asyncio
async def test_change_history_by_document_ignores_period(database):
    result = await call(database, "change_history", QA_PL, 2, document_name="요구사항정의서")
    assert [item["version_number"] for item in result.items] == [2, 1]
    assert result.sources[0]["version"] == "HEAD v2" and result.sources[1]["version"] == "v1"


@pytest.mark.asyncio
async def test_change_history_empty_period(database):
    result = await call(database, "change_history", QA_PL, 2, since=NOW + timedelta(days=1))
    assert result.empty and "없습니다" in result.text


# ── impact ──

@pytest.mark.asyncio
async def test_impact_for_targeted_team_shows_my_response_and_team_status(database):
    result = await call(database, "impact", QA_PL, 2)
    assert len(result.items) == 1
    item = result.items[0]
    assert item["version_id"] == 2 and item["my_response"] is None
    assert item["teams"][0]["team_name"] == "QA" and item["teams"][0]["responded_count"] == 1
    assert "미응답" in result.text and "QA 확인 완료(1/2명)" in result.text


@pytest.mark.asyncio
async def test_impact_for_untargeted_team(database):
    assert (await call(database, "impact", DEV, 1)).empty
    single = await call(database, "impact", DEV, 1, document_name="요구사항정의서")
    assert single.items[0]["my_team_targeted"] is False
    assert "알림 대상이 아니었습니다" in single.text


@pytest.mark.asyncio
async def test_impact_for_pm_shows_all_teams(database):
    result = await call(database, "impact", PM, None)
    assert [item["version_id"] for item in result.items] == [2]
    assert "영향 팀: QA 확인 완료(1/2명)" in result.text


@pytest.mark.asyncio
async def test_impact_minor_change_has_no_notifications(database):
    result = await call(database, "impact", QA_PL, 2, document_name="QA 테스트")
    assert result.items[0]["minor"] is True


def test_now_kst_is_kst():
    assert tool_base.now_kst().tzinfo == KST


@pytest.mark.asyncio
async def test_find_head_mine_without_team(database):
    result = await call(database, "find_head", PM, None, team="mine")
    assert result.empty and "소속 팀이 없어" in result.text
