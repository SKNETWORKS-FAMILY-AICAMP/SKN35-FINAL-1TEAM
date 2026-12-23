"""챗봇 DB 도구: 실제 SQL(SQLite)로 권한 필터·기간·빈 결과를 확인한다."""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.assistant.routing import stub_tool_args
from app.assistant.tools import TOOLS, ToolArgs
from app.assistant.tools import base as tool_base
from app.assistant.tools.base import (
    KST,
    MAX_ITEMS,
    build_result,
    resolve_period,
    resolve_scoped_period,
)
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
    assert "안 읽음" in result.items[1]["상태"] and "2일이 지나 리마인드됨" in result.items[1]["상태"]
    assert result.sources[1] == {"doc": "01_요구사항정의서.xlsx", "version": "v2", "section": "변경 알림 · 리마인드", "version_id": 2}


@pytest.mark.asyncio
async def test_my_todo_empty_when_all_answered(database):
    result = await call(database, "my_todo", QA, 2)  # 작업 필요로 응답했고 승인권자도 아님
    assert result.empty and result.sources == []


def _result_notification(session, notification_id, approval_id, to, **values):
    session.add(Notification(notification_id=notification_id, approval_id=approval_id, project_id=1, to_user_id=to,
                             from_user_id=30, title="결과", created_at=RECENT,
                             **{"type": NotificationType.APPROVAL_RESULT, **values}))
    session.flush()


@pytest.mark.asyncio
async def test_my_todo_counts_unread_approval_result_like_the_screen(database):
    _, session = database
    _result_notification(session, 11, 2, 20)
    _result_notification(session, 12, 2, 20, is_read=YN.Y)  # 읽음
    _result_notification(session, 13, 4, 20)  # 삭제된 문서
    _result_notification(session, 14, 2, 50)  # 다른 사람
    asked = await call(database, "my_todo", QA_PL, 2, todo_kind="notifications", question="내가 아직 확인 안 한 거 있어?")
    assert "확인하지 않은 알림은 2건입니다 (응답할 변경 알림 1건, 읽지 않은 승인 알림 1건)" in asked.text
    assert asked.text.startswith("이 프로젝트에서") and asked.final  # 범위·건수를 LLM이 고쳐 쓰지 않는다
    assert "문서 승인 결과 알림 안 읽음: 01_요구사항정의서.xlsx" in asked.text
    assert [item["kind"] for item in asked.items] == ["change_notification", "unread_notification"]
    # 분류기가 "변경 알림"으로 풀어 써도 입력한 말로 판단한다
    rewritten = await call(database, "my_todo", QA_PL, 2, todo_kind="notifications",
                           question="아직 확인하지 않은 변경 알림이 있어?", typed_question="내가 아직 확인 안 한 거 있어?")
    assert len(rewritten.items) == 2
    # 응답할 변경 알림만 물으면 섞지 않는다
    change = await call(database, "my_todo", QA_PL, 2, todo_kind="notifications", question="응답 안 한 변경 알림 보여줘")
    assert change.text.startswith("이 프로젝트에서 응답하지 않은 변경 알림은 1건입니다.") and len(change.items) == 1
    todo = await call(database, "my_todo", QA_PL, 2, question="내 할 일")
    assert "3건" in todo.text and todo.items[-1]["kind"] == "unread_notification"
    assert todo.final


@pytest.mark.asyncio
async def test_my_todo_does_not_repeat_rejected_submission_as_unread_result(database):
    _, session = database
    _version(session, 8, 1, 3, team=1, member=10, name="01_요구사항정의서.xlsx", base=2, summary=["쿠폰 2장 허용"])
    session.add(DocumentApproval(approval_id=8, version_id=8, to_user_id=30, from_user_id=10,
                                 status=ApprovalStatus.REJECTED, approval_mode=ApprovalMode.NORMAL,
                                 is_self_approval=YN.N, decided_at=RECENT, created_at=RECENT, reject_reason="불일치"))
    session.flush()
    _result_notification(session, 11, 8, 10)
    todo = await call(database, "my_todo", DEV, 1, question="내 할 일")
    assert [item["kind"] for item in todo.items] == ["my_submission"]


@pytest.mark.asyncio
async def test_my_todo_submissions_show_status_approver_and_reject_reason(database):
    _, session = database
    _version(session, 8, 1, 3, team=1, member=10, name="01_요구사항정의서.xlsx", base=2, summary=["쿠폰 2장 허용"])
    session.add(DocumentApproval(approval_id=8, version_id=8, to_user_id=30, from_user_id=10,
                                 status=ApprovalStatus.REJECTED, approval_mode=ApprovalMode.NORMAL,
                                 is_self_approval=YN.N, decided_at=RECENT, created_at=RECENT,
                                 reject_reason="SFR-011과 불일치"))
    session.flush()
    mine = await call(database, "my_todo", DEV, 1, todo_kind="submissions", document_name="요구사항")
    assert mine.items[0]["status"] == "반려" and "반려 사유: SFR-011과 불일치" in mine.text
    assert "쿠폰 2장 허용" in mine.text  # 내 제출본은 요약을 보여 준다
    assert {item["kind"] for item in mine.items} == {"my_submission"}
    # 종류 없이 물으면 최근 반려된 내 제출본도 할 일로 보여 준다
    todo = await call(database, "my_todo", DEV, 1)
    assert [item["kind"] for item in todo.items] == ["my_submission"]


@pytest.mark.asyncio
async def test_my_todo_pending_submission_names_approver(database):
    result = await call(database, "my_todo", QA, 2, todo_kind="submissions")
    assert result.items[0]["status"] == "승인 대기" and "승인권자 사용자22" in result.text
    assert result.text.startswith("내가 제출한 승인 요청 2건입니다")
    # 승인 전에는 버전 번호가 없다: "vNone"으로 보이지 않게 한다
    assert "None" not in result.text and "version_number" not in result.items[0]
    assert result.sources[0]["version"] == "승인 대기"


@pytest.mark.asyncio
async def test_unnumbered_versions_never_show_none(database):
    _, session = database
    pending = await call(database, "my_todo", QA_PL, 2, todo_kind="approvals")
    assert "None" not in pending.text and "version_number" not in pending.items[0]
    session.get(DocumentApproval, 7).status = ApprovalStatus.REJECTED  # 반려하면 버전 번호를 지운다
    session.get(DocumentApproval, 7).decided_at = RECENT
    session.get(DocumentApproval, 7).reject_reason = "근거 부족"
    session.flush()
    mine = await call(database, "my_todo", QA, 2, todo_kind="submissions")
    history = await call(database, "change_history", QA_PL, 2, topic_terms=["QA 테스트 케이스"])
    assert "반려" in mine.text and "반려" in history.text
    assert "vNone" not in mine.text + history.text


@pytest.mark.asyncio
async def test_my_todo_approvals_only_and_non_approver(database):
    pl = await call(database, "my_todo", QA_PL, 2, todo_kind="approvals")
    assert [item["kind"] for item in pl.items] == ["approval_request"]  # 알림을 섞지 않는다
    # 승인 대기본은 번호가 없다: 승인하면 받을 번호(v2)와 제출자를 코드가 그대로 답한다
    assert f"QA 테스트 케이스.xlsx v2(승인하면 반영될 버전) (제출 사용자{QA}" in pl.text and pl.final
    member = await call(database, "my_todo", QA, 2, todo_kind="approvals")
    assert member.empty and member.text == "승인권자(PM·PL)가 아니라 내가 승인할 요청이 없습니다."
    notes = await call(database, "my_todo", QA_PL, 2, todo_kind="notifications")
    assert [item["kind"] for item in notes.items] == ["change_notification"]


@pytest.mark.asyncio
async def test_my_todo_lists_responded_notifications(database):
    mine = await call(database, "my_todo", QA, 2, todo_kind="responded", question="내가 작업 필요 누른 거 뭐야?")
    assert [item["version_id"] for item in mine.items] == [2] and "내 응답 작업 필요" in mine.text
    mine = await call(database, "my_todo", QA, 2, todo_kind="responded", team="mine", question="내가 응답한 알림")
    assert "내가 응답한 변경은 1건" in mine.text  # 분류기가 team=mine을 줘도 내 응답이다
    assert (await call(database, "my_todo", QA, 2, todo_kind="responded", question="내가 작업 불필요로 답한 거?")).empty
    assert (await call(database, "my_todo", QA_PL, 2, todo_kind="responded", question="내가 응답한 알림")).empty  # 미응답
    # 팀: QA PL은 미응답, 팀원은 작업 필요
    team = await call(database, "my_todo", QA_PL, 2, todo_kind="responded", question="우리 팀이 작업 필요로 응답한 건?")
    assert "우리 팀(QA)이" in team.text and "작업 필요 1명, 작업 불필요 0명, 미응답 1명" in team.text
    other = await call(database, "my_todo", DEV, 1, todo_kind="responded", question="QA팀이 작업 필요로 답한 변경")
    assert "QA 팀이" in other.text and len(other.items) == 1
    late = await call(database, "my_todo", QA, 2, todo_kind="responded", period="today", question="오늘 내가 응답한 거")
    assert late.empty and "오늘 받은 알림 중" in late.text


@pytest.mark.asyncio
async def test_responded_notifications_hide_unreadable_documents_and_need_team(database):
    session = database[1]
    session.get(DocumentVersion, 2).document_grade = DocumentGrade.TEAM_PRIVATE  # 개발팀 내부 문서로 바뀜
    session.flush()
    assert (await call(database, "my_todo", QA_PL, 2, todo_kind="responded", question="우리 팀이 응답한 변경")).empty
    pm = await call(database, "my_todo", PM, None, todo_kind="responded", question="우리 팀이 응답한 변경")
    assert pm.empty and "소속 팀이 없어" in pm.text


@pytest.mark.parametrize(("question", "expected"), [
    ("작업 필요로 응답한 건", "NEED_WORK"), ("'작업 불필요'로 답한 변경", "NOT_NEED"), ("작업 없음 누른 거", "NOT_NEED"),
    ("작업 필요 없다고 한 거", "NOT_NEED"), ("응답한 알림 전부", None), ("작업 필요랑 작업 불필요 응답한 거", None),
])
def test_asked_response(question, expected):
    from app.assistant.tools.my_todo import asked_response
    assert asked_response(question) == expected


@pytest.mark.parametrize(("question", "expected"), [
    ("지난주 바뀐 거 요약하고 우리 팀 영향 있는지 알려줘", True),
    ("배송 정책 뭐가 바뀌었고 우리 팀도 고쳐야 해?", True),
    ("승인된 변경 정리하고 우리 팀이 봐야 할 거 알려줘", True),
    ("전결 한도 언제 바뀌었어?", False),
    ("지난주에 우리 팀 영향 있는 변경 있어?", False),
    ("비밀번호 바뀐 거 우리 팀도 작업해야 돼?", False),
])
def test_asks_changes_and_impact(question, expected):
    from app.assistant.routing import asks_changes_and_impact
    assert asks_changes_and_impact(question) is expected


@pytest.mark.asyncio
async def test_impact_with_changes_tells_contents_for_untargeted_team(database):
    # 개발팀은 요구사항정의서 v2의 알림 대상이 아니다: 대상이 아니라는 답과 함께 무엇이 바뀌었는지도 나온다
    result = await call(database, "impact", DEV, 1, document_name="요구사항정의서", with_changes=True)
    item = next(i for i in result.items if i["version_id"] == 2)
    assert item["my_team_targeted"] is False and item["summary"]
    assert "알림 대상이 아니었습니다" in result.text and item["summary"][0] in result.text


@pytest.mark.asyncio
async def test_impact_with_changes_hides_unreadable_documents(database):
    session = database[1]
    session.get(DocumentVersion, 2).document_grade = DocumentGrade.TEAM_PRIVATE  # 개발팀 내부 문서로 바뀜
    session.flush()
    result = await call(database, "impact", QA_PL, 2, with_changes=True)
    assert all(item["version_id"] != 2 for item in result.items)


@pytest.mark.asyncio
async def test_items_tell_requested_period(database):
    asked = await call(database, "change_history", QA_PL, 2, period="this_month")
    plain = await call(database, "change_history", QA_PL, 2, document_name="요구사항정의서")
    assert all("이번 달" in item["조회 기간"] for item in asked.items)
    assert plain.items and "조회 기간" not in plain.items[0]


def test_rule_todo_kind():
    from app.assistant.routing import rule_todo_kind
    assert rule_todo_kind("반려된 내 제출본 사유 알려줘") == "submissions"
    assert rule_todo_kind("내가 올린 테스트케이스 승인됐어?") == "submissions"
    assert rule_todo_kind("내가 승인할 요청 몇 건이야?") == "approvals"
    assert rule_todo_kind("리마인드 온 거 뭐야?") == "notifications"
    assert rule_todo_kind("내 할 일 뭐 있어?") is None
    assert rule_todo_kind("내가 낸 변경 요청 지금 어떤 상태야?") == "submissions"
    assert rule_todo_kind("우리 팀이 작업 필요로 응답한 건 뭐였지?") == "responded"
    assert rule_todo_kind("작업 불필요 누른 변경") == "responded"
    for unanswered in ("응답 안 한 알림 있어?", "응답해야 할 알림", "아직 응답하지 않은 알림", "내가 응답한 적 없는 알림"):
        assert rule_todo_kind(unanswered) == "notifications"


# ── find_head ──

@pytest.mark.asyncio
async def test_find_head_respects_team_private_and_flags_pending(database):
    qa = await call(database, "find_head", QA_PL, 2)
    names = {item["document"] for item in qa.items}
    assert names == {"01_요구사항정의서.xlsx", "QA 테스트 케이스.xlsx"}  # 개발팀 팀 내부·삭제·다른 프로젝트 제외
    assert next(i for i in qa.items if i["document"] == "QA 테스트 케이스.xlsx")["pending"].startswith("새 버전이 승인 대기")

    dev = await call(database, "find_head", DEV, 1, team="mine")
    assert {item["document"] for item in dev.items} == {"01_요구사항정의서.xlsx", "개발 메모.docx"}


@pytest.mark.asyncio
async def test_find_head_by_name(database):
    result = await call(database, "find_head", PM, None, document_name="요구사항정의서")
    assert [s["version"] for s in result.sources] == ["HEAD v2"]


def test_name_stem_and_mentions():
    from app.assistant.tools.find_head import mentions, name_stem
    assert name_stem("08_데이터이행계획서.docx") == "데이터이행"
    assert name_stem("[E2E] 05_인터페이스정의서_회원상품.docx") == "인터페이스정의서회원상품"
    assert mentions("데이터 이행 정책서 최신본 줘", "08_데이터이행계획서.docx")
    assert not mentions("최신본 목록 보여줘", "08_데이터이행계획서.docx")
    assert mentions("협력사포털 인터페이스정의서 HEAD 버전", "06_인터페이스정의서_협력사포털.docx")
    assert not mentions("협력사포털 인터페이스정의서", "05_인터페이스정의서_회원상품.docx")
    from app.assistant.tools.find_head import asks_for_list, mentions_loosely
    assert mentions_loosely("데이터 이행 정책서 최신본 줘", "11_데이터이행_보관정책서.docx")
    assert asks_for_list("최신본 목록 보여줘") and not asks_for_list("결제 승인 API 명세 최신본")
    # LLM을 쓰지 못할 때의 보조 규칙: "목록"이라는 말 없이도 목록 요청으로 본다
    assert asks_for_list("지금 올라와있는 문서들 알려줘") and asks_for_list("최신 HEAD 문서들 알려달라고")


def test_named_document():
    from app.assistant.tools.find_head import named_document
    names = ["ERD", "UI가이드_퍼블리싱목록", "WBS_일정표", "데이터이행_보관정책서", "아키텍처_보안_권한설계서", "요구사항정의서",
             "인터페이스정의서_주문결제", "인터페이스정의서_회원상품", "테스트계획서", "테스트케이스_결과서", "화면설계서"]
    for question, expected in (
        ("UI 가이드 최신본 몇 버전이야?", "UI가이드_퍼블리싱목록"),
        ("아키텍처 설계서에서 달라진 점 알려줘", "아키텍처_보안_권한설계서"),
        ("테스트케이스 결과서 최신본", "테스트케이스_결과서"),
        ("요구사항 정의서 뭐 바뀌었어?", "요구사항정의서"),
        ("인터페이스정의서 회원상품 바뀐 거", "인터페이스정의서_회원상품"),
        ("주문·결제 인터페이스정의서 몇 버전이야?", "인터페이스정의서_주문결제"),
        ("인터페이스 정의서 바뀐 거 있어?", "인터페이스정의서"),  # 두 문서를 함께 찾는다
        # 종류 말이 없으면 문서를 가리킨다고 보지 않는다
        ("요구사항 바뀐 거 있어?", None), ("테스트케이스 몇 개야?", None), ("보안 규칙 언제 바뀌었어?", None),
        ("이번 달 일정표 보여줘", None), ("최근 승인된 문서 보여 줘", None),
        ("UI 가이드랑 아키텍처 설계서 바뀐 거", None),  # 서로 다른 두 문서는 하나로 고르지 않는다
    ):
        assert named_document(question, names) == expected, question


def test_asks_approved_documents():
    from app.assistant.routing import asks_approved_documents
    assert asks_approved_documents("최근 승인된 문서 보여 줘") and asks_approved_documents("이번 주 승인된 변경 뭐 있어?")
    for mine in ("내가 올린 문서 중 승인된 문서", "내 문서 중 승인된 문서 있어?", "승인할 문서 있어?", "승인된 변경 알림 보여줘"):
        assert not asks_approved_documents(mine), mine


@pytest.mark.asyncio
async def test_find_head_single_document_shows_approval_time_summary_and_link(database):
    result = await call(database, "find_head", QA_PL, 2, document_name="요구사항정의서")
    assert "승인 반영" in result.text and "이 버전 변경 요약: 무료배송 기준이 7만 원으로 바뀜" in result.text
    assert result.sources[0]["document_id"] == 1 and result.items[0]["reflected"].startswith("승인 반영")
    # 시각은 한국 시간 표기 (UTC 원문을 넘기면 LLM이 답에 그대로 쓴다)
    assert re.fullmatch(r"승인 반영 \d{2}/\d{2} \d{2}:\d{2}", result.items[0]["reflected"])


@pytest.mark.asyncio
async def test_find_head_pending_says_head_is_still_available(database):
    result = await call(database, "find_head", QA_PL, 2, document_name="QA 테스트")
    assert "지금 볼 수 있는 최신본은 HEAD v1입니다. 새 버전이 승인 대기 중이라 아직 반영 전입니다" in result.text


@pytest.mark.asyncio
async def test_find_head_other_teams_private_document_is_refused_without_list(database):
    result = await call(database, "find_head", QA_PL, 2, question="개발 메모 최신본 줘")
    assert result.empty and result.items == []
    assert result.text == "요청한 문서는 다른 팀의 팀 내부 문서라 볼 수 없어요. 필요하면 소유 팀(개발)에 요청하세요."
    assert "개발 메모" not in result.text  # 문서 이름은 답에 넣지 않는다


@pytest.mark.asyncio
async def test_find_head_without_any_visible_head_says_so(database, monkeypatch):
    import importlib
    module = importlib.import_module("app.assistant.tools.find_head")  # 패키지의 find_head는 함수라 모듈을 직접 가져온다

    async def no_heads(*_):
        return []
    monkeypatch.setattr(module.doc_repo, "list_head_documents", no_heads)
    # 분류가 후보를 찾지 못해도([]) 문서 이름을 다시 묻지 않고, 볼 수 있는 HEAD가 없다고 답한다
    result = await call(database, "find_head", QA_PL, 2, question="지금 올라와있는 문서들 알려줘", document_candidates=[])
    assert result.empty and result.text == module.EMPTY_PROJECT


@pytest.mark.asyncio
async def test_find_head_list_all_returns_every_visible_head(database):
    result = await call(database, "find_head", QA_PL, 2, question="지금 올라와있는 문서들 알려줘", list_all=True)
    assert {item["document"] for item in result.items} == {"01_요구사항정의서.xlsx", "QA 테스트 케이스.xlsx"}


@pytest.mark.asyncio
async def test_find_head_candidates_from_search_and_not_found(database):
    found = await call(database, "find_head", QA_PL, 2, question="TC 정의된 문서 최신본",
                       topic_terms=["TC"], document_candidates=["QA 테스트 케이스.xlsx"])
    assert [i["document"] for i in found.items] == ["QA 테스트 케이스.xlsx"]
    assert found.text.startswith("질문과 관련된 HEAD 문서는 1건입니다.")
    missing = await call(database, "find_head", QA_PL, 2, question="정산 화면 최신본",
                         topic_terms=["정산 화면"], document_candidates=[])
    assert missing.empty and missing.text.startswith("어떤 문서인지 찾지 못했어요.")
    assert "볼 수 있는 비슷한 문서:" in missing.text
    # 문서·주제 없이 물으면 지금처럼 전체 목록
    assert len((await call(database, "find_head", QA_PL, 2, question="최신본 목록 보여줘")).items) == 2


@pytest.mark.asyncio
async def test_head_candidates_keeps_close_scores(monkeypatch):
    from app.assistant import nodes

    async def search_documents(user, project_id, question):
        return [{"document_name": "A", "rerank_score": 5.0, "text": "a"},
                {"document_name": "B", "rerank_score": 3.5, "text": "b"},
                {"document_name": "C", "rerank_score": 1.0, "text": "c"}]

    monkeypatch.setattr(nodes, "search_documents", search_documents)
    assert await nodes.head_candidates(None, 1, ["TB_ORDER"]) == ["A", "B"]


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
    assert re.fullmatch(r"\d{2}/\d{2} \d{2}:\d{2}", result.items[0]["decided_at"]) and "changes_count" not in result.items[0]
    assert result.items[1]["version_label"] == "v1 (새 문서)"


@pytest.mark.asyncio
async def test_change_history_names_approver(database):
    result = await call(database, "change_history", QA_PL, 2, document_name="요구사항정의서")
    assert result.items[0]["approver"] == f"사용자{PM}(PM)"
    assert f"승인, 승인자 사용자{PM}(PM))" in result.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "expected", "approver"), [
    (ApprovalMode.SELF, "자기 승인, 승인자", f"사용자{QA}(MEMBER)"),
    (ApprovalMode.SKIP, "승인 생략 문서라 바로 반영", None),
    (ApprovalMode.MINOR, "자동 반영(경미)", None),
])
async def test_change_history_does_not_invent_approver(database, mode, expected, approver):
    database[1].get(DocumentApproval, 6).approval_mode = mode
    database[1].flush()
    result = await call(database, "change_history", QA_PL, 2, document_name="QA 테스트")
    assert expected in result.text and result.items[0]["approver"] == approver
    assert ("승인자" in result.text) is bool(approver)


@pytest.mark.asyncio
async def test_change_history_names_approver_who_left_project(database):
    database[1].get(ProjectMember, 30).is_deleted = YN.Y
    database[1].flush()
    result = await call(database, "change_history", QA_PL, 2, document_name="요구사항정의서")
    assert result.items[0]["approver"] == f"사용자{PM}(PM)"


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
    assert item["version_id"] == 2 and item["my_response"] == "미응답"
    assert re.fullmatch(r"\d{2}/\d{2} \d{2}:\d{2}", item["decided_at"])
    assert item["teams"][0]["팀"] == "QA" and item["teams"][0]["응답한 팀원 수"] == 1
    assert "미응답" in result.text and "QA 확인 완료(1/2명)" in result.text
    assert "우리 팀(QA)이 영향 대상인 변경은 1건" in result.text and "전체 영향 팀" not in result.text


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


# ── 주제어·기간 (26.12.17) ──

def test_resolve_period_yesterday_and_months():
    now = datetime(2026, 12, 16, 15, 0, tzinfo=KST)
    assert resolve_period(ToolArgs(period="yesterday"), default_days=7, now=now)[:2] == (
        datetime(2026, 12, 15, tzinfo=KST), datetime(2026, 12, 16, tzinfo=KST))
    assert resolve_period(ToolArgs(period="this_month"), default_days=7, now=now)[:2] == (
        datetime(2026, 12, 1, tzinfo=KST), None)
    assert resolve_period(ToolArgs(period="last_month"), default_days=7, now=now)[:2] == (
        datetime(2026, 11, 1, tzinfo=KST), datetime(2026, 12, 1, tzinfo=KST))


def test_scoped_period_drops_recent_when_document_or_topic_given():
    now = datetime(2026, 12, 16, 15, 0, tzinfo=KST)
    assert resolve_scoped_period(ToolArgs(period="recent", topic_terms=["배송비"]), default_days=7, now=now) == (
        None, None, "전체 기간")
    assert resolve_scoped_period(ToolArgs(document_name="화면설계서"), default_days=7, now=now)[:2] == (None, None)
    # 기간을 분명히 말하면 그 기간 안에서만 거른다
    assert resolve_scoped_period(ToolArgs(period="last_week", topic_terms=["배송비"]), default_days=7, now=now)[2] == "지난주"
    assert resolve_scoped_period(ToolArgs(period="recent"), default_days=7, now=now)[2] == "최근 7일"


def test_stub_tool_args_extracts_ids_and_new_periods():
    assert stub_tool_args("IF-008 주문 API 어제 바뀌었어? TB_ORDER도")["topic_terms"] == ["IF-008", "TB_ORDER"]
    assert stub_tool_args("어제 승인된 거")["period"] == "yesterday"
    assert stub_tool_args("지난달 변경")["period"] == "last_month"
    assert "topic_terms" not in stub_tool_args("지난주 뭐 바뀌었어?")


@pytest.mark.asyncio
async def test_change_history_topic_ignores_default_period(database):
    # 문서 이름도 주제어로 찾는다. 30일 전 v1까지 나온다 (기본 7일에 잘리지 않음)
    result = await call(database, "change_history", QA_PL, 2, topic_terms=["요구사항"])
    assert [item["version_number"] for item in result.items] == [2, 1]
    assert "전체 기간 동안 '요구사항' 관련 승인된 변경은 2건" in result.text


@pytest.mark.asyncio
async def test_change_history_topic_matches_summary_only_and_empty(database):
    result = await call(database, "change_history", QA_PL, 2, topic_terms=["7만 원"])
    assert [item["version_id"] for item in result.items] == [2]
    # ID가 있으면 ID로만 찾는다: 함께 온 일반어('기준')가 다른 변경을 끌어오지 않는다
    assert (await call(database, "change_history", QA_PL, 2, topic_terms=["TB_MEMBER", "기준"])).empty
    empty = await call(database, "change_history", QA_PL, 2, topic_terms=["리뷰"])
    assert empty.empty and "'리뷰' 관련 승인된 변경이 없습니다" in empty.text


@pytest.mark.asyncio
async def test_change_history_topic_adds_rejected_and_pending_notes(database):
    _, session = database
    _version(session, 8, 1, 3, team=1, member=10, name="01_요구사항정의서.xlsx", base=2, summary=["쿠폰 2장 허용"])
    session.add(DocumentApproval(approval_id=8, version_id=8, to_user_id=30, from_user_id=10,
                                 status=ApprovalStatus.REJECTED, approval_mode=ApprovalMode.NORMAL,
                                 is_self_approval=YN.N, decided_at=RECENT, created_at=RECENT,
                                 reject_reason="SFR-011과 불일치"))
    session.flush()
    rejected = await call(database, "change_history", QA_PL, 2, topic_terms=["쿠폰"])
    assert "승인된 변경은 없습니다" in rejected.text and "반려 사유: SFR-011과 불일치" in rejected.text
    assert rejected.sources[0]["version"] == "반려"
    # 승인 대기 건은 내용(요약)을 답하지 않는다
    pending = await call(database, "change_history", QA_PL, 2, topic_terms=["QA 테스트"])
    note = next(item for item in pending.items if item.get("status") == "PENDING")
    assert note["summary"] == [] and "승인 전이라 내용은 답하지 않습니다" in pending.text


@pytest.mark.asyncio
async def test_impact_with_changes_counts_only_approved_and_notes_rejected(database):
    _, session = database
    _version(session, 8, 1, 3, team=1, member=10, name="01_요구사항정의서.xlsx", base=2, summary=["쿠폰 2장 허용"])
    session.add(DocumentApproval(approval_id=8, version_id=8, to_user_id=30, from_user_id=10,
                                 status=ApprovalStatus.REJECTED, approval_mode=ApprovalMode.NORMAL,
                                 is_self_approval=YN.N, decided_at=RECENT, created_at=RECENT,
                                 reject_reason="SFR-011과 불일치"))
    session.flush()
    result = await call(database, "impact", QA_PL, 2, topic_terms=["쿠폰"], with_changes=True)
    assert "'쿠폰' 관련 승인된 변경이 없어 우리 팀(QA)에 영향이 있는 변경도 없습니다." in result.lead
    assert "승인된 변경 0건" in result.text  # 반려 건은 승인된 변경으로 세지 않는다
    assert "(참고·반려)" in result.text and "반려 사유: SFR-011과 불일치" in result.text


@pytest.mark.asyncio
async def test_impact_topic_lead_states_verdict_for_asked_team(database):
    qa = await call(database, "impact", QA_PL, 2, topic_terms=["7만 원"])
    assert qa.lead == "우리 팀(QA)은 01_요구사항정의서.xlsx HEAD v2 승인 변경의 영향 대상입니다."
    assert qa.text.startswith(qa.lead)
    dev = await call(database, "impact", DEV, 1, topic_terms=["7만 원"])
    assert dev.lead == "우리 팀(개발)은 01_요구사항정의서.xlsx HEAD v2 승인 변경의 영향 알림 대상이 아니었습니다. 이 변경으로 이 팀에 요청된 작업은 없습니다."
    # 질문에 다른 팀이 나오면 그 팀 기준으로 판정한다 (내 응답은 적지 않는다)
    other = await call(database, "impact", DEV, 1, topic_terms=["7만 원"], question="무료배송 바뀐 거 QA팀 영향 있어?")
    assert other.lead == "QA 팀은 01_요구사항정의서.xlsx HEAD v2 승인 변경의 영향 대상입니다."
    assert "내 응답" not in other.text
    # 관련 승인 변경이 없어도 팀 이름을 넣어 판정한다 ("우리 팀이 어느 팀인지 모른다"고 하지 않게)
    none = await call(database, "impact", QA_PL, 2, topic_terms=["리뷰"])
    assert none.empty and none.text.startswith(
        "전체 기간 동안 '리뷰' 관련 승인된 변경이 없어 우리 팀(QA)에 영향이 있는 변경도 없습니다.")
    # PM(팀 없음)이 팀을 말하지 않으면 판정 문장 없이 전체 팀 현황
    assert (await call(database, "impact", PM, None, topic_terms=["7만 원"])).lead is None


@pytest.mark.asyncio
async def test_impact_topic_explains_untargeted_team(database):
    dev = await call(database, "impact", DEV, 1, topic_terms=["7만 원"])
    assert dev.items[0]["my_team_targeted"] is False and dev.items[0]["my_team"] == "개발"
    # 질문자 팀 이름과 실제 알림 대상 팀을 함께 적는다 (다른 팀을 물어도 답할 수 있게)
    assert "우리 팀(개발)이 알림 대상이 아니었습니다. 알림 대상 팀: QA." in dev.text
    qa = await call(database, "impact", QA_PL, 2, topic_terms=["7만 원"])
    assert qa.items[0]["version_id"] == 2 and "'7만 원' 관련" in qa.text
    assert "우리 팀(QA)이 영향 대상입니다" in qa.text and "전체 영향 팀: QA 확인 완료(1/2명)" in qa.text
    assert (await call(database, "impact", QA_PL, 2, topic_terms=["리뷰"])).empty


# ── 주제어 보강 (26.12.18) ──

def _ver(version_id, *summary):
    return SimpleNamespace(version_id=version_id, name="문서", summary=list(summary), analysis_changes=[])


def test_filter_by_topic_falls_back_to_distinct_words():
    from app.assistant.tools.base import filter_by_topic
    rows = [(None, _ver(1, "SFR-001 비밀번호 규칙 8~20자 → 10~20자")), (None, _ver(2, "배송비 문구 변경"))]
    # 한 덩어리 주제어가 정확히 맞지 않으면 일반어(최소·길이)를 빼고 낱말로 다시 찾는다
    assert [row[1].version_id for row in filter_by_topic(["비밀번호 최소 길이"], rows)] == [1]
    assert filter_by_topic(["최소 길이"], rows) == []  # 일반어만 남으면 찾지 않는다
    assert filter_by_topic(["SFR-999"], rows) == []  # ID는 정확히만


def test_partial_topic_marks_rows_matching_only_some_words():
    from app.assistant.tools.base import filter_by_topic, partial_topic
    rows = [(None, _ver(1, "인수 테스트 파일럿 협력사 5개사 → 10개사")), (None, _ver(2, "구매 단가 유효기간 12개월"))]
    def found(*terms):
        matched = filter_by_topic(list(terms), rows)
        return [row[1].version_id for row in matched], partial_topic(list(terms), matched)
    assert found("협력사 평가", "평가 기준") == ([1], True)  # '협력사'만 맞는다: 확정하지 않는다
    assert found("파일럿 업체") == ([1], True)  # 맞는 변경일 수도 있어 버리지 않는다
    assert found("협력사 정책") == ([1], False)  # 일반어를 빼면 모두 맞는다
    assert found("구매 기획") == ([2], False)
    assert found("파일럿") == ([1], False) and found("리뷰") == ([], False)


@pytest.mark.asyncio
async def test_change_history_does_not_assert_partial_topic_match(database):
    result = await call(database, "change_history", QA_PL, 2, topic_terms=["무료배송 쿠폰"])
    assert "정확히 일치하는 것을 찾지 못했습니다" in result.text and result.items[0]["topic_match"] == "partial"
    exact = await call(database, "change_history", QA_PL, 2, topic_terms=["무료배송 기준"])
    assert "승인된 변경은 1건입니다" in exact.text and "topic_match" not in exact.items[0]


def test_follow_up_rows_link_same_changed_value():
    from app.assistant.tools.base import follow_up_rows
    topic = (None, _ver(1, "SFR-012 무료배송 기준 50,000원 → 70,000원"))
    table = (None, _ver(2, "TB_ORDER.DLV_FEE 설명 70,000원 반영"))
    other = (None, _ver(3, "비밀번호 규칙 8~20자 → 10~20자"))
    assert [(row[1].version_id, value) for row, value in follow_up_rows([topic], [topic, table, other])] == [
        (2, "70,000원")]
    assert follow_up_rows([(None, _ver(4, "SCR-011 오탈자 수정"))], [table]) == []  # 숫자 값이 없으면 잇지 않는다


def test_mentioned_team():
    from app.assistant.tools.base import mentioned_team
    teams = {1: "회원·상품 업무개발", 2: "공통기술·연계&데이터(DA)", 3: "QA", 4: "업무분석·기획"}
    assert mentioned_team("회원·상품팀 영향 있어?", teams) == 1
    assert mentioned_team("이번 변경이 공통기술·연계&데이터(DA)팀에 영향 있어?", teams) == 2
    assert mentioned_team("허용 오차 바뀐 거 QA 영향 있어?", teams) == 3
    assert mentioned_team("지난주 결제 기획 바뀐 거 우리 팀 영향 있어?", teams) is None  # 이름 조각만으로는 아님


@pytest.mark.asyncio
async def test_change_history_says_reason_is_not_recorded(database):
    note = "바뀐 이유가 따로 저장되어 있지 않습니다"
    asked = await call(database, "change_history", QA_PL, 2, topic_terms=["무료배송"], question="무료배송 기준 왜 바뀌었어?")
    assert note in asked.text
    for question in ("무료배송 기준 언제 바뀌었어?", "무료배송 반려 사유 알려줘"):
        other = await call(database, "change_history", QA_PL, 2, topic_terms=["무료배송"], question=question)
        assert note not in other.text


@pytest.mark.asyncio
async def test_impact_which_team_lists_target_teams(database):
    which = await call(database, "impact", DEV, 1, topic_terms=["7만 원"], question="무료배송 바뀐 건 어느 팀이 봐야 해?")
    assert which.lead == "관련 승인 변경 1건의 영향 알림 대상 팀은 QA입니다."


@pytest.mark.asyncio
async def test_impact_widens_period_when_topic_has_no_change_in_it(database):
    result = await call(database, "impact", QA_PL, 2, topic_terms=["7만 원"], period="today", question="이번 무료배송 변경 영향 있어?")
    assert result.lead.startswith("오늘에는 관련 승인 변경이 없어 전체 기간에서 찾았습니다. 우리 팀(QA)은")
    assert not any("조회 기간" in item for item in result.items)


@pytest.mark.asyncio
async def test_head_passages_with_respects_visibility_and_team(database):
    from app.assistant.tools import queries
    from app.documents.models import DocumentChunk
    db, session = database
    for chunk_id, version_id, text in ((1, 2, "SFR-012 무료 배송 7만 원 | 담당 개발팀: QA"), (2, 3, "무료배송 메모"),
                                       (3, 6, "TC-016 무료배송"), (4, 1, "옛 버전 무료배송")):
        session.add(DocumentChunk(chunk_id=chunk_id, version_id=version_id, chunk_idx=0, text=text, embedding=[0.0] * 1024,
                                  text_hash="h", model_revision="m", parser_hash="p", chunker_hash="c", mask_key_hash="k"))
    session.flush()

    async def found(user_id, team_id, **kwargs):
        rows = await queries.head_passages_with(db, session.get(User, user_id), 1, team_id, ["무료배송"], **kwargs)
        return {row["chunk_id"] for row in rows}

    assert await found(QA_PL, 2) == {1, 3}  # 개발팀 '팀 내부' 문서와 옛 버전은 나오지 않는다
    assert await found(DEV, 1) == {1, 2, 3}
    assert await found(QA_PL, 2, owner_team="QA") == {1, 3}  # QA 문서 + QA가 담당 개발팀으로 적힌 문단
    assert await found(DEV, 1, owner_team="개발") == {1, 2}
    assert await queries.pending_document_ids(db, 1) == {5}


@pytest.mark.asyncio
async def test_impact_untargeted_team_is_told_where_the_item_is_written(database):
    """대상이 아닌 팀: 판정 이유를 지어내지 않고, 그 팀이 맡은 산출물에 바뀐 항목이 적혀 있는지만 알린다."""
    from app.documents.models import DocumentChunk
    _, session = database
    args = {"topic_terms": ["무료배송 기준"], "question": "무료배송 기준 바뀐 거 우리 팀 영향 있어?"}
    before = await call(database, "impact", DEV, 1, **args)
    assert "영향 알림 대상이 아니었습니다. 이 변경으로 이 팀에 요청된 작업은 없습니다. 볼 수 있는 개발 문서에 바뀐 항목('무료배송')이 적힌 곳을 찾지 못해" in before.lead
    for chunk_id, text, heading in ((1, "화면 ID: SCR-005 | 담당 개발팀: 개발", "화면 목록"),
                                    (2, "설명: 5만 원 이상 무료배송 배지", "SCR-005 상품 상세 > Description")):
        session.add(DocumentChunk(chunk_id=chunk_id, version_id=6, chunk_idx=chunk_id, text=text, heading=heading,
                                  embedding=[0.0] * 1024, text_hash="h", model_revision="m", parser_hash="p",
                                  chunker_hash="c", mask_key_hash="k"))
    session.flush()
    after = await call(database, "impact", DEV, 1, **args)
    assert after.lead.endswith("바뀐 항목이 이 팀 관련 문서에 적힌 곳: '무료배송' QA 테스트 케이스.xlsx SCR-005 (QA 문서).")
    targeted = await call(database, "impact", QA_PL, 2, **args)
    assert "적힌 곳" not in targeted.lead


def test_follow_up_ignores_values_of_other_topics():
    """한 요약에 함께 적힌 다른 변경의 값(12개월)으로 잇지 않는다."""
    from app.assistant.tools.base import changed_values, follow_up_rows
    both = _ver(1, "SFR-010 단가 유효기간 최대 6개월 → 12개월, SFR-020 수량 허용 오차 ±2% → ±1%")
    assert changed_values(both) == ["12개월", "±1%"]
    assert changed_values(both, ["허용 오차"]) == ["±1%"]
    month, percent = (None, _ver(2, "VALID_TO 설명 12개월")), (None, _ver(3, "BR-14 오차 ±1%"))
    assert follow_up_rows([(None, both)], [month, percent], terms=["허용 오차"]) == [(percent, "±1%")]


@pytest.mark.parametrize("text, expected", [
    ("전자계약 결과 통지가 5분 주기 폴링에서 서명 완료 즉시 웹훅으로 변경됐습니다.", "전자계약 결과 통지가 5분 주기 폴링 → 서명 완료 즉시 웹훅 변경됐습니다."),
    ("이행 제외 기준이 15일 미만에서 30일 미만으로 변경됐다.", "이행 제외 기준이 15일 미만 → 30일 미만 변경됐다."),
    ("BR-07에서 결재 구간은 1,000만원 이상 → 2,000만원 이상으로 변경.", None),
    ("요구사항정의서에서 무료배송 기준을 70,000원으로 변경했습니다.", None),
    ("결제 화면에서 완료 화면으로 이동합니다.", None),
    ("SCR-008에서 70,000원으로 수정했습니다.", None),
])
def test_with_arrows(text, expected):
    from app.assistant.tools.base import with_arrows
    assert with_arrows(text) == (expected or text)


def test_sentence_summary_links_same_value():
    """화살표 없이 문장으로 적힌 요약도 바뀐 값을 읽는다."""
    from app.assistant.passages import approved_already, stale_places
    from app.assistant.tools.base import changed_values
    summary = "발주 승인 한도 기준을 1,000만원 미만에서 2,000만원 미만으로 변경했습니다."
    assert changed_values(_ver(1, summary)) == ["2,000만원"]
    row = {"document_name": "a.xlsx", "owner_team": "QA", "heading": None, "text": "TC ID: TC-016 | 승인 한도 1,000만원 경계"}
    assert stale_places([row], "승인 한도", [summary], "QA", []) == [("a.xlsx TC-016", "1,000만원", "QA")]
    webhook = ["전자계약 결과 통지가 5분 주기 폴링에서 서명 완료 즉시 웹훅으로 변경됐습니다."]
    assert approved_already("전자계약이 웹훅으로 바뀌면?", ["전자계약"], webhook)
    assert not approved_already("전자계약이 폴링으로 바뀌면?", ["전자계약"], webhook)


TEAM_NAMES = ["구매·발주 업무개발", "회원·상품 업무개발", "QA", "PMO"]


@pytest.mark.parametrize("question, expected", [
    ("우리 팀 리더가 누구야?", True),
    ("QA팀 PL 누구야", True),
    ("회원·상품팀 팀장 누구야?", True),
    ("이 프로젝트 PM 이름 알려줘", True),
    ("마케팅팀 리더 누구야?", False),  # 없는 팀
    ("구매팀장 누구야?", False),  # 고객사 직책
    ("PM이 누구한테 승인 요청해?", False),
    ("우리 팀 리더 누구고 배송비 얼마야?", False),
])
def test_asks_team_lead(question, expected):
    from app.assistant.tools.team_lead import asks_team_lead
    assert asks_team_lead(question, TEAM_NAMES) is expected


@pytest.mark.parametrize("question, expected", [
    ("정책서 바뀐 거 다 반영됐어?", True),
    ("배송비 기준 변경 아직 반영 안 된 곳 있어?", True),
    ("변경 사항이 반영되지 않은 곳이 있어?", True),
    ("ERP에 매출 전표 다 반영됐는지 어떻게 알아?", False),
    ("비밀번호 바뀐 거 우리도 반영해야 해?", False),
])
def test_asks_reflection(question, expected):
    from app.assistant.tools.reflection import asks_reflection
    assert asks_reflection(question) is expected


def _row(name, text, heading="1. 표", team="QA"):
    return {"document_name": name, "heading": heading, "text": text, "owner_team": team}


def test_unreflected_places_compare_same_item_only():
    from app.assistant.passages import unreflected_places, value_changes
    changes, unchecked = value_changes(
        ["4장 단가 유효기간 최대 6개월 → 12개월, 서명 결과 폴링 → 웹훅", "SFR-012 무료배송 기준 50,000원 → 70,000원"], None)
    assert [(change.old, change.new) for change in changes] == [("6개월", "12개월"), ("50,000원", "70,000원")]
    assert unchecked == ["서명 결과 폴링 → 웹훅"]
    rows = [
        _row("tc.xlsx", "TC ID: TC-010 | 시나리오: 단가 유효기간 상한 6개월\nTC ID: TC-011 | 보관: 반려 후 6개월"),
        _row("req.xlsx", "요구사항 ID: SFR-010 | 단가 유효기간은 6개월에서 12개월로 바뀌었다"),
        _row("if.docx", "항목명: deliveryFee | 설명: 50,000원 이상 0원", heading="IF-008 주문 > 응답"),
        _row("if.docx", "항목명: x | 설명: 150,000원 이상", heading="IF-009 주문 > 응답"),
        _row("process.docx", "규칙 ID: BR-12 | 내용: 50,000원 이상 무료배송", heading="P-04 주문·결제 > 업무 규칙"),
    ]
    assert [(row["document_name"], place) for _, row, place in unreflected_places(rows, changes)] == [
        ("tc.xlsx", "TC-010"), ("if.docx", "IF-008"), ("process.docx", "P-04 BR-12")]


def test_value_changes_skips_reverted_change():
    from app.assistant.passages import value_changes
    changes, _ = value_changes(["납기 회신 기한 3영업일 → 2영업일", "납기 회신 기한 2영업일 → 3영업일"], None)
    assert [(change.old, change.new) for change in changes] == [("3영업일", "2영업일")]


ORDER = {"TB_ORDER": {"ORD_NO", "ORD_DT", "PAY_AMT", "ORD_STAT_CD"}, "TB_ITEM": {"ORD_NO", "QTY"}}


@pytest.mark.parametrize("sql, ok", [
    ("SELECT DATE_FORMAT(ORD_DT, '%Y-%m') AS ym, SUM(PAY_AMT) AS total FROM TB_ORDER WHERE ORD_STAT_CD = 'PAID' GROUP BY ym;", True),
    ("SELECT o.ORD_NO, SUM(i.QTY) AS q FROM TB_ORDER o JOIN TB_ITEM i ON i.ORD_NO = o.ORD_NO GROUP BY o.ORD_NO", True),
    ("WITH m AS (SELECT PAY_AMT AS amt FROM TB_ORDER) SELECT SUM(amt) AS s FROM m", True),
    ("SELECT SALES_AMT FROM TB_ORDER", False),  # 없는 컬럼
    ("SELECT o.QTY FROM TB_ORDER o", False),  # 다른 테이블의 컬럼
    ("SELECT ORD_NO FROM TB_ORDER WHERE ORD_STAT_CD = 'DONE'", False),  # 문서에 없는 코드
    ("DELETE FROM TB_ORDER", False),
    ("SELECT ORD_NO FROM TB_ORDER; DROP TABLE TB_ORDER", False),
    ("SELECT ORD_NO FROM TB_SECRET", False),
])
def test_sql_problems(sql, ok):
    from app.assistant.tools.sql import sql_problems
    assert (sql_problems(sql, ORDER, "코드: PAID | 코드명: 결제완료") == []) is ok


def test_pick_tables_by_korean_name():
    from app.assistant.tools.sql import asks_sql, pick_tables
    lines = ["테이블명: TB_ORDER | 테이블 한글명: 주문 | 컬럼명: ORD_NO | 컬럼 한글명: 주문번호",
             "테이블명: TB_CART | 테이블 한글명: 장바구니 | 컬럼명: QTY | 컬럼 한글명: 수량"]
    assert pick_tables("주문을 월별로 세는 쿼리 짜줘", lines) == ["TB_ORDER"]
    assert pick_tables("TB_SECRET 쿼리 짜줘", lines) == []
    assert asks_sql("SQL로 TB_ORDER 월별 매출 쿼리 짜줘") and not asks_sql("SQL 튜닝이 뭐야?")


@pytest.mark.asyncio
async def test_team_lead_names_project_pl_and_pm(database):
    mine = await call(database, "team_lead", QA, 2, question="우리 팀 리더 누구야?")
    assert mine.text == f"우리 팀(QA)의 리더(PL)는 사용자{QA_PL}님이에요 [1]." and mine.final
    other = await call(database, "team_lead", QA, 2, question="개발팀 리더 누구야?")
    assert other.text == "개발 팀에 등록된 리더(PL)가 없어요 [1]."
    assert f"PM은 사용자{PM}님" in (await call(database, "team_lead", QA, 2, question="PM 누구야?")).text
    everyone = await call(database, "team_lead", PM, None, question="우리 팀 리더 누구야?")
    assert everyone.text.count("\n") == 1 and "@" not in everyone.text


@pytest.mark.asyncio
async def test_reflection_finds_old_value_and_respects_access(database):
    from app.documents.models import DocumentChunk
    _, session = database
    session.get(DocumentVersion, 2).summary = ["무료배송 기준 5만원 → 7만원"]
    for chunk_id, version_id, text in (
        (901, 2, "요구사항 ID: SFR-012 | 무료배송 기준 7만원"),
        (902, 6, "TC ID: TC-016 | 시나리오: 무료배송 경계 5만원"),
        (903, 3, "TC ID: TC-099 | 개발 메모 무료배송 5만원"),  # 개발팀 '팀 내부' 문서
        (904, 4, "TC ID: TC-098 | 삭제된 문서 무료배송 5만원"),
    ):
        session.add(DocumentChunk(chunk_id=chunk_id, version_id=version_id, chunk_idx=0, text=text, heading="1. 표",
                                  embedding=[0.0] * 1024, text_hash="h", model_revision="r", parser_hash="p",
                                  chunker_hash="c", mask_key_hash="m"))
    session.flush()
    qa = await call(database, "reflection", QA, 2, document_name="요구사항정의서")
    assert [source["section"] for source in qa.sources] == ["TC-016"] and qa.final
    assert qa.sources[0]["version_id"] == 6
    assert "TC-099" not in qa.text and "볼 수 없는 팀 내부 문서 1개" in qa.text and "승인 대기 중" in qa.text
    dev = await call(database, "reflection", DEV, 1, document_name="요구사항정의서", team="mine")
    assert [source["section"] for source in dev.sources] == ["TC-099"]
    assert dev.sources[0]["version_id"] == 3
    nothing = await call(database, "reflection", QA, 2, topic_terms=["회의실"])
    assert nothing.empty and "찾지 못해" in nothing.text


@pytest.mark.asyncio
async def test_sql_refuses_to_change_data(database):
    result = await call(database, "sql", QA, 2, question="TB_ORDER 전부 지우는 SQL 짜줘")
    assert result.empty and "조회용" in result.text


def test_asked_sections_and_summary_ids():
    from app.assistant.tools.find_head import asked_sections, summary_ids
    headings = ["화면 목록", "SCR-007 주문서 > Description", "SCR-008 주문 완료", "SCR-009 주문 내역·상세",
                "SCR-014 [관리자] 주문 관리"]
    assert asked_sections("주문서 화면에서 바뀐 부분", ["주문서 화면"], headings) == {"SCR-007": "주문서"}
    assert asked_sections("주문 내역 상세 화면 바뀐 거", None, headings) == {"SCR-009": "주문 내역·상세"}
    assert asked_sections("SCR-008 바뀐 거", None, headings) == {"SCR-008": "주문 완료"}
    assert asked_sections("최신본 바뀐 거", None, headings) == {}
    assert summary_ids("SCR-006·007 배송비 문구 50,000원 → 70,000원 (SCR-005 배지는 누락)") == {"SCR-005", "SCR-006", "SCR-007"}
    assert summary_ids("SFR-001, 003 수정") == {"SFR-001", "SFR-003"}


@pytest.mark.asyncio
async def test_find_head_shows_history_of_asked_section(database, monkeypatch):
    import sys
    module = sys.modules["app.assistant.tools.find_head"]
    _, session = database
    session.get(DocumentVersion, 1).summary = ["SCR-006·007 배송비 문구 5만원 → 7만원"]
    session.get(DocumentVersion, 2).summary = ["SCR-011 포인트 문구 수정"]
    session.flush()

    async def headings(db, version_id):
        return ["SCR-007 주문서 > Description", "SCR-011 쿠폰·포인트"]

    monkeypatch.setattr(module.queries, "version_headings", headings)
    asked = await call(database, "find_head", QA, 2, document_name="요구사항정의서",
                       question="요구사항정의서 최신본 주고 주문서 화면에서 바뀐 부분 알려줘")
    assert "주문서(SCR-007) 변경 이력: v1" in asked.text and "SCR-011" not in asked.text
    plain = await call(database, "find_head", QA, 2, document_name="요구사항정의서", question="요구사항정의서 최신본 바뀐 거")
    assert "이 버전 변경 요약: SCR-011 포인트 문구 수정" in plain.text


@pytest.mark.parametrize("sql, notes, bad", [
    ("SELECT 1 FROM TB_ORDER WHERE ORD_STAT_CD IN ('CONFIRMED', 'CANCELED')",
     ["구매확정(CONFIRMED)만 매출에 포함하고 취소(CANCELED)는 매출에서 제외합니다."], True),
    ("SELECT 1 FROM TB_ORDER WHERE ORD_STAT_CD = 'CANCELED'", ["취소 주문은 빼요."], True),
    ("SELECT 1 FROM TB_ORDER WHERE ORD_STAT_CD IN ('CONFIRMED')",
     ["구매확정(CONFIRMED)만 포함하고 취소(CANCELED)는 제외합니다."], False),
    ("SELECT 1 FROM TB_ORDER WHERE ORD_STAT_CD NOT IN ('CANCELED')", ["취소는 제외해요."], False),
    ("SELECT 1 FROM TB_ORDER WHERE ORD_STAT_CD <> 'CANCELED'", ["취소는 제외해요."], False),
])
def test_sql_contradicting_its_assumptions(sql, notes, bad):
    from app.assistant.tools.sql import contradictions
    codes = "코드그룹: ORD_STAT | 코드: CONFIRMED | 코드명: 구매확정\n코드그룹: ORD_STAT | 코드: CANCELED | 코드명: 취소"
    assert bool(contradictions(sql, notes, codes)) is bad


@pytest.mark.parametrize("question, topic", [
    ("허용 오차 문서마다 다른데 뭐가 맞아?", ["허용 오차"]),
    ("리드타임이 문서별로 다른데 어느 게 맞아?", ["리드타임"]),
])
def test_asks_which_correct(question, topic):
    from app.assistant.tools.reflection import asks_which_correct, correct_topic
    assert asks_which_correct(question) and correct_topic(question) == topic
    assert not asks_which_correct("허용 오차 몇 %야?")


def test_with_notes_adds_only_missing_lines():
    from app.assistant.answer_post import with_notes
    notes = ["같은 값을 반영한 후속 변경: 03_화면설계서.pptx v3 — SCR-008 납기요청일 10영업일",
             "아직 옛 값(7영업일)이 적힌 곳: 02_업무프로세스정의서.docx P-03 BR-08"]
    answer = "03_화면설계서.pptx v3에서 SCR-008이 10영업일로 바뀌었어요 [1]."
    assert with_notes(answer, notes) == answer + "\n" + notes[1]


@pytest.mark.asyncio
async def test_find_head_gives_page_and_asked_section(database, monkeypatch):
    import sys
    module = sys.modules["app.assistant.tools.find_head"]

    async def headings(db, version_id):
        return ["SCR-007 주문서 > Description"]

    monkeypatch.setattr(module.queries, "version_headings", headings)
    result = await call(database, "find_head", QA, 2, document_name="요구사항정의서",
                        question="요구사항정의서 주문서 화면 최신 거 링크 보내줘")
    assert "물은 항목: 주문서(SCR-007)" in result.text and "문서 화면: /documents/1" in result.text
    plain = await call(database, "find_head", QA, 2, document_name="요구사항정의서", question="요구사항정의서 최신본 줘")
    assert "문서 화면" not in plain.text


@pytest.mark.asyncio
async def test_change_history_notes_stale_places_of_topic(database, monkeypatch):
    import sys
    module = sys.modules["app.assistant.tools.change_history"]

    async def head_passages_with(db, user, project_id, team_id, words, **kwargs):
        return [{"chunk_id": 1, "document_id": 5, "version_id": 6, "document_name": "QA 테스트 케이스.xlsx",
                 "version_number": 1, "heading": "1. 표", "text": "TC ID: TC-016 | 무료배송 기준 5만원", "owner_team": "QA"}]

    monkeypatch.setattr(module.queries, "head_passages_with", head_passages_with)
    _, session = database
    session.get(DocumentVersion, 2).summary = ["SFR-012 무료배송 기준 5만원 → 7만원"]
    session.flush()
    result = await call(database, "change_history", QA, 2, topic_terms=["무료배송"])
    assert result.notes == ["아직 옛 값(5만원)이 적힌 곳: QA 테스트 케이스.xlsx TC-016"]
    assert result.text.endswith(result.notes[0])


@pytest.mark.asyncio
async def test_my_todo_hides_other_teams_private_notification(database):
    """알림을 받은 뒤 팀을 옮긴 사람에게 옛 팀의 '팀 내부' 문서가 보이지 않는다."""
    _, session = database
    version = session.get(DocumentVersion, 2)
    version.document_grade, version.project_team_id = DocumentGrade.TEAM_PRIVATE, 1
    session.flush()
    result = await call(database, "my_todo", QA_PL, 2, todo_kind="notifications")
    assert all(item.get("version_id") != 2 for item in result.items)
