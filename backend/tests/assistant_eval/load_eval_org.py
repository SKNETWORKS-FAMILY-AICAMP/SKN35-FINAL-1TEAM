"""챗봇 권한·도구 평가용 데이터: 평가 프로젝트(load_eval_docset.py로 만든 것)에 사람·팀·공개 범위·변경 이력·알림을 넣는다.

원본 (data/docset/1_문서세트):
- 회사_인원풀.xlsx: 직원 → 평가용 계정 (이메일 eval.<사번>@nuri-it.example), 프로젝트별 팀·PL·멤버
- <프로젝트>/문서이력.xlsx 'HEAD 현황': 문서별 소유 팀·공개 범위·승인 설정
- <프로젝트>/문서이력.xlsx '변경 요청': 버전·승인 이력 (승인·반려·승인 대기)
- <프로젝트>/변경이력_정답.xlsx '영향 팀 라벨': 승인된 변경의 알림 대상 팀 (소유 팀 + 영향 있음)

알림 응답은 원본에 없어 아래 규칙으로 만든다 (기록 문서에도 적는다).
- 업무 시점(A 2026-11-18, B 2026-11-19) 기준 처리일이 RESPONDED_DAYS일 이상 지난 변경: 모두 응답함
  (영향 있음 팀 → 작업 필요, 소유 팀(영향 없음) → 작업 없음)
- 그보다 최근 변경: 미응답. 2일 이상 지났으면 리마인드됨
게스트(X001~)는 서비스에 게스트 계정 개념이 없어 만들지 않는다.

이전 버전 파일은 저장소에만 올리고 청크는 만들지 않는다 (챗봇 검색은 HEAD만 본다).
다시 실행하면 평가 프로젝트의 알림·승인·이전 버전을 지우고 다시 만든다. 계정·팀·멤버는 있으면 그대로 쓴다.

backend 폴더에서 (load_eval_docset.py를 먼저 실행해 둔다):
    PYTHONPATH=. uv run python tests/assistant_eval/load_eval_org.py
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
from load_eval_docset import DOCSET, PROJECTS
from sqlalchemy import delete, select, update

from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
    UserLevel,
)
from app.db.session import SessionLocal, engine
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.notifications.models import Notification
from app.organizations.models import User, UserStatus
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam
from app.storage import get_storage
from app.storage.keys import company_key

KST = ZoneInfo("Asia/Seoul")
BUSINESS_DATE = {"A": date(2026, 11, 18), "B": date(2026, 11, 19)}  # 질문셋 정답의 '오늘'
RESPONDED_DAYS = 7
EMAIL = "eval.{}@nuri-it.example"
NO_LOGIN = "!eval-no-login"  # 활성 계정은 비밀번호 해시가 필요하다. 해시 형식이 아니라 로그인할 수 없다
GRADES = {
    "사내 공개": DocumentGrade.COMPANY_PUBLIC,
    "프로젝트 내부": DocumentGrade.PROJECT_PRIVATE,
    "팀 내부": DocumentGrade.TEAM_PRIVATE,
    "외부 공유": DocumentGrade.EXTERNAL_SHARED,
}
STATUSES = {"승인": ApprovalStatus.APPROVED, "반려": ApprovalStatus.REJECTED, "승인 대기": ApprovalStatus.PENDING}
_SABUN = re.compile(r"E\d{3}")
_FILE_NO = re.compile(r"^\d{2}_(.+)\.[^.]+$")


def rows(path: Path, sheet: str, skip: int = 3) -> list[tuple]:
    sheet_rows = openpyxl.load_workbook(path, read_only=True, data_only=True)[sheet].iter_rows(values_only=True)
    return [row for row in list(sheet_rows)[skip:] if row and row[0]]


def sabuns(text: str | None) -> list[str]:
    return _SABUN.findall(text or "")


def kst(day: str | date | datetime, hour: int) -> datetime:
    if isinstance(day, datetime):
        day = day.date()
    if isinstance(day, str):
        day = date.fromisoformat(day[:10])
    return datetime.combine(day, time(hour), KST)


def doc_title(filename: str) -> str:
    """'01_요구사항정의서.xlsx' → '요구사항정의서'"""
    match = _FILE_NO.match(filename)
    return match.group(1) if match else filename


@dataclass
class Change:
    change_id: str
    document: str
    base: int
    requested: int
    status: ApprovalStatus
    author: str
    approver: str
    mode: ApprovalMode
    requested_on: str
    decided_on: str | None
    summary: str
    reject_reason: str | None
    file: str


def load_changes(folder: Path) -> list[Change]:
    changes = []
    for row in rows(folder / "문서이력.xlsx", "변경 요청"):
        kind = str(row[7] or "")
        mode = (ApprovalMode.SELF if kind.startswith("자기 승인")
                else ApprovalMode.SKIP if kind.startswith("승인 생략") else ApprovalMode.NORMAL)
        authors = sabuns(row[5])
        approvers = sabuns(row[6]) or authors
        changes.append(Change(
            change_id=row[0], document=row[1], base=int(str(row[2])[1:]), requested=int(str(row[3])[1:]),
            status=STATUSES[row[4]], author=authors[0], approver=approvers[0], mode=mode,
            requested_on=str(row[8]), decided_on=str(row[9]) if row[9] else None,
            summary=str(row[11] or ""), reject_reason=row[12], file=str(row[13]),
        ))
    return changes


async def ensure_users(db, company_id: int) -> dict[str, User]:
    people = rows(DOCSET / "회사_인원풀.xlsx", "직원·프로젝트 배치", skip=4)
    users: dict[str, User] = {}
    for row in people:
        sabun, name = row[0], row[1]
        email = EMAIL.format(sabun.lower())
        user = await db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(company_id=company_id, name=name, email=email,
                        status=UserStatus.ACTIVE, user_type=UserLevel.LIMITED,
                        password_hash=NO_LOGIN)
            db.add(user)
            await db.flush()
        users[sabun] = user
    return users


async def ensure_teams(db, tag: str, project: Project, users: dict[str, User]) -> tuple[dict, dict]:
    """팀 이름 → ProjectTeam, 사번 → ProjectMember. PM은 팀 없이 PM으로, 원래 PM(적재한 사용자)은 멤버에서 뺀다."""
    teams: dict[str, ProjectTeam] = {}
    roster: dict[str, tuple[str, ProjectMemberRole]] = {}
    pm = None
    for row in rows(DOCSET / "회사_인원풀.xlsx", "프로젝트별 팀 구성"):
        if row[0] != tag:
            continue
        team_name = row[1]
        team = await db.scalar(select(ProjectTeam).where(
            ProjectTeam.project_id == project.project_id, ProjectTeam.name == team_name))
        if team is None:
            team = ProjectTeam(project_id=project.project_id, name=team_name, description=row[5],
                               keywords=[k.strip() for k in str(row[6] or "").split(",") if k.strip()])
            db.add(team)
            await db.flush()
        teams[team_name] = team
        leaders = sabuns(row[2])
        if "PM" in str(row[2]):
            pm = leaders[0]
        else:
            roster.update({s: (team_name, ProjectMemberRole.PL) for s in leaders})
        roster.update({s: (team_name, ProjectMemberRole.MEMBER) for s in sabuns(row[3]) if s not in roster})

    # 적재 때 PM으로 넣은 사용자를 빼야 프로젝트당 PM 1명 조건을 지킨다
    await db.execute(update(ProjectMember).where(
        ProjectMember.project_id == project.project_id, ProjectMember.role == ProjectMemberRole.PM,
        ProjectMember.user_id != users[pm].user_id).values(is_deleted=YN.Y))
    roster[pm] = ("", ProjectMemberRole.PM)

    members: dict[str, ProjectMember] = {}
    for sabun, (team_name, role) in roster.items():
        user = users[sabun]
        member = await db.scalar(select(ProjectMember).where(
            ProjectMember.project_id == project.project_id, ProjectMember.user_id == user.user_id))
        team_id = None if role == ProjectMemberRole.PM else teams[team_name].project_team_id
        if member is None:
            member = ProjectMember(project_id=project.project_id, user_id=user.user_id, role=role,
                                   project_team_id=team_id)
            db.add(member)
        else:
            member.role, member.project_team_id, member.is_deleted = role, team_id, YN.N
        await db.flush()
        members[sabun] = member
    return teams, members


async def reset_history(db, project_id: int) -> None:
    """이전 실행이 만든 알림·승인·이전 버전을 지운다 (HEAD 버전과 청크는 남긴다)."""
    doc_ids = select(Document.document_id).where(Document.project_id == project_id)
    version_ids = select(DocumentVersion.version_id).where(DocumentVersion.document_id.in_(doc_ids))
    await db.execute(delete(Notification).where(Notification.project_id == project_id))
    await db.execute(delete(DocumentApproval).where(DocumentApproval.version_id.in_(version_ids)))
    await db.execute(update(DocumentVersion).where(DocumentVersion.document_id.in_(doc_ids))
                     .values(base_version_id=None))
    heads = select(Document.head_version_id).where(Document.project_id == project_id)
    chunked = select(DocumentChunk.version_id)
    await db.execute(delete(DocumentVersion).where(
        DocumentVersion.document_id.in_(doc_ids), DocumentVersion.version_id.not_in(heads),
        DocumentVersion.version_id.not_in(chunked)))


def save_file(company_id: int, tag: str, label: str, path: Path) -> tuple[str, str]:
    key = company_key(company_id, "head", f"chatbot_eval_{tag}_{label}_{path.name}")
    try:
        with path.open("rb") as file:
            get_storage().save(key, file)
    except FileExistsError:  # 다시 실행: 같은 키는 같은 원본이다
        pass
    return key, hashlib.sha256(path.read_bytes()).hexdigest()


async def load_project(db, tag: str, users: dict[str, User]) -> dict:
    folder_name, project_name = PROJECTS[tag]
    folder = DOCSET / folder_name
    project = await db.scalar(select(Project).where(Project.name == project_name))
    if project is None:
        raise SystemExit(f"{project_name}이 없습니다. load_eval_docset.py를 먼저 실행하세요.")
    teams, members = await ensure_teams(db, tag, project, users)
    await reset_history(db, project.project_id)
    await db.flush()

    # HEAD 현황: 문서 제목 → (소유 팀, 공개 범위, 승인 설정)
    settings = {row[1]: (row[2], GRADES[row[3]], row[4]) for row in rows(folder / "문서이력.xlsx", "HEAD 현황")}
    heads = {
        doc_title(version.name): (document, version)
        for document, version in (await db.execute(
            select(Document, DocumentVersion)
            .join(DocumentVersion, DocumentVersion.version_id == Document.head_version_id)
            .where(Document.project_id == project.project_id))).all()
    }
    pm = next(m for m in members.values() if m.role == ProjectMemberRole.PM)
    changes = load_changes(folder)
    by_version = {(c.document, c.requested): c for c in changes if c.status == ApprovalStatus.APPROVED}

    # 문서마다 v1 ~ HEAD 버전 행 (HEAD 행은 이미 있다) + 반려·승인 대기 제출본
    versions: dict[tuple[str, int], DocumentVersion] = {}
    for title, (document, head) in heads.items():
        if title.startswith("em_") and title not in settings:
            # 추가 검색 평가 문서는 문서이력에 정의되지 않아 적재 시 공개 범위를 유지한다.
            head.upload_user = pm.project_member_id
            print(f"  {tag} {head.name}: 추가 검색 문서 (기존 프로젝트 내부 범위, 변경 이력 없음)")
            continue
        owner, grade, approval_setting = settings[title]
        owner_team = teams[owner].project_team_id
        document.need_approval = YN.N if approval_setting == "승인 생략" else YN.Y
        for number in range(1, head.version_number + 1):
            change = by_version.get((title, number))
            author = members[change.author] if change else members.get(
                next((s for s, m in members.items() if m.project_team_id == owner_team), ""), pm)
            if number == head.version_number:
                version = head
            else:
                path = folder / f"v{number}" / head.name
                key, digest = save_file(project.company_id, tag, f"v{number}", path)
                version = DocumentVersion(document_id=document.document_id, name=head.name, version_number=number,
                                          upload_user=author.project_member_id, s3_path=key, file_hash=digest)
                db.add(version)
            version.document_grade, version.project_team_id = grade, owner_team
            version.upload_user = author.project_member_id
            version.summary = [change.summary] if change else []
            version.created_at = kst(change.requested_on if change else "2026-10-01", 10)
            versions[(title, number)] = version
        await db.flush()
        for number in range(2, head.version_number + 1):
            versions[(title, number)].base_version_id = versions[(title, number - 1)].version_id

    labels: dict[str, list[tuple[str, str]]] = {}
    for row in rows(folder / "변경이력_정답.xlsx", "영향 팀 라벨"):
        labels.setdefault(row[0], []).append((row[2], str(row[3])))

    today = BUSINESS_DATE[tag]
    counts = {"approvals": 0, "notifications": 0, "unanswered": 0}
    for change in changes:
        _, grade, _ = settings[change.document]
        document, head = heads[change.document]
        if change.status == ApprovalStatus.APPROVED:
            version = versions[(change.document, change.requested)]
        else:  # 반려·승인 대기 제출본: 새 버전 행 (HEAD가 아니다)
            key, digest = save_file(project.company_id, tag, change.change_id, folder / change.file)
            version = DocumentVersion(
                document_id=document.document_id, name=head.name, version_number=change.requested,
                upload_user=members[change.author].project_member_id, s3_path=key, file_hash=digest,
                base_version_id=versions[(change.document, change.base)].version_id,
                document_grade=grade, project_team_id=head.project_team_id, summary=[change.summary],
                created_at=kst(change.requested_on, 10))
            db.add(version)
            await db.flush()
        approval = DocumentApproval(
            version_id=version.version_id, to_user_id=members[change.approver].project_member_id,
            from_user_id=members[change.author].project_member_id,
            is_self_approval=YN.Y if change.approver == change.author else YN.N,
            approval_mode=change.mode, status=change.status, reject_reason=change.reject_reason,
            created_at=kst(change.requested_on, 10),
            decided_at=kst(change.decided_on, 17) if change.decided_on else None)
        db.add(approval)
        await db.flush()
        counts["approvals"] += 1

        if change.status == ApprovalStatus.PENDING:
            db.add(Notification(
                approval_id=approval.approval_id, project_id=project.project_id,
                to_user_id=approval.to_user_id, from_user_id=approval.from_user_id,
                type=NotificationType.APPROVAL_REQUEST, title="문서 승인 요청",
                content=f"'{head.name}' 문서의 승인을 요청했습니다.", created_at=approval.created_at))
            continue
        if change.status != ApprovalStatus.APPROVED:
            continue

        # 알림 대상: 소유 팀 + 영향 있음 팀 (영향 팀 라벨)
        targets = [(team, label) for team, label in labels.get(change.change_id, [])
                   if label.startswith("소유 팀") or label == "영향 있음"]
        team_ids = [teams[team].project_team_id for team, _ in targets]
        version.analysis_metadata = {**(version.analysis_metadata or {}), "notification_targets": {
            "project_id": project.project_id, "team_ids": team_ids, "summary": change.summary}}
        age = (today - date.fromisoformat(change.decided_on)).days
        for team, label in targets:
            response = None
            if age >= RESPONDED_DAYS:
                response = "NOT_NEED" if label == "소유 팀" else "NEED_WORK"
            for sabun, member in members.items():
                if member.project_team_id != teams[team].project_team_id or sabun == change.author:
                    continue
                db.add(Notification(
                    approval_id=approval.approval_id, project_id=project.project_id,
                    to_user_id=member.project_member_id, from_user_id=approval.from_user_id,
                    type=NotificationType.DOCUMENT_CHANGE, title="문서 변경 알림",
                    content=change.summary, response=response, is_read=YN.Y if response else YN.N,
                    created_at=approval.decided_at,
                    reminded_at=approval.decided_at + timedelta(days=2) if not response and age >= 2 else None))
                counts["notifications"] += 1
                counts["unanswered"] += response is None
    await db.flush()
    return {"project_id": project.project_id, "teams": len(teams), "members": len(members), **counts}


async def main() -> None:
    async with SessionLocal() as db:
        company_id = (await db.scalar(select(Project).where(Project.name == PROJECTS["A"][1]))).company_id
        users = await ensure_users(db, company_id)
        for tag in PROJECTS:
            print(tag, await load_project(db, tag, users))
        await db.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
