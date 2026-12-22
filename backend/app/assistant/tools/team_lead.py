"""팀 리더·PM: 프로젝트에 등록된 PL과 PM의 이름. 문서에는 없는 정보라 멤버 정보에서 찾는다.

프로젝트 화면이 모든 멤버에게 보여 주는 것(팀 이름, PL·PM 이름)만 답한다. 이메일·연락처는 답하지 않는다.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import ToolArgs, ToolResult, mentioned_team, team_label
from app.organizations import repository as user_repo
from app.organizations.models import User
from app.projects import repository as project_repo

# '팀장'은 "우리 팀장"·"○○팀 팀장"만 본다. "구매팀장"은 문서에 적힌 고객사 직책일 수 있다
_ROLE = r"(?:리더|피엘|피엠|프로젝트\s*매니저|(?<![A-Za-z])(?:PL|PM)(?![A-Za-z])|(?:(?<=팀)|(?<=팀\s)|(?<=우리\s))팀장)"
_ASKS_LEAD = re.compile(
    rf"{_ROLE}(?:님)?(?:은|는|이|가)?\s*(?:누구|누군|이름)|누가\s*.{{0,20}}?{_ROLE}(?:님)?(?:이야|야|이에요|예요|인가|이지|지|임|\?|$)",
    re.IGNORECASE)
_PM = re.compile(r"피엠|프로젝트\s*매니저|(?<![A-Za-z])PM(?![A-Za-z])", re.IGNORECASE)
_FILLER = re.compile(rf"{_ROLE}(?:님|은|는|이|가)*|누구\S*|누군\S*|누가|이름\S*|알려\s*(?:줘|주세요)|우리|저희|이?\s*프로젝트의?|지금|현재|혹시|그럼|좀|팀(?:의|은|는)?|[?.!~\s]+", re.IGNORECASE)


def asks_team_lead(question: str, team_names: list[str]) -> bool:
    """팀 리더·PM이 누구인지만 묻는지. 다른 요청이나 모르는 팀 이름이 섞여 있으면 거짓 (평소대로 답한다)."""
    if not _ASKS_LEAD.search(question):
        return False
    names = [re.sub(r"\s", "", name).lower() for name in team_names]
    rest = _FILLER.sub(" ", question).split()
    return all(any(re.sub(r"팀$", "", word).lower() in name for name in names) for word in rest)


async def team_lead(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    question = args.question or ""
    teams = await queries.all_team_names(db, project_id)
    asked = mentioned_team(question, teams)
    if _PM.search(question) and asked is None:
        member = await project_repo.get_pm_member(db, project_id)
        pm = await user_repo.get_active_user_by_id(db, member.user_id) if member else None
        return _result([f"이 프로젝트의 PM은 {pm.name}님이에요" if pm else "이 프로젝트에 등록된 PM이 없어요"])
    leads: dict[int, list[str]] = {}
    for member, person in await project_repo.get_project_pls_with_users(db, project_id):
        leads.setdefault(member.project_team_id, []).append(person.name)

    def line(target: int, name: str) -> str:
        people = ", ".join(f"{person}님" for person in leads.get(target, []))
        return f"{name}의 리더(PL)는 {people}이에요" if people else f"{name}에 등록된 리더(PL)가 없어요"

    target = asked or team_id
    if target in teams:
        name = team_label(teams[target])
        return _result([line(target, name if asked and asked != team_id else f"우리 팀({teams[target]})")])
    # 팀이 없는 사용자(PM 등)가 팀을 말하지 않으면 모든 팀을 알린다
    return _result([line(key, team_label(name)) for key, name in teams.items()])


def _result(lines: list[str]) -> ToolResult:
    return ToolResult(
        items=[{"내용": lines}], sources=[{"doc": "프로젝트 팀 구성", "version": "", "section": "팀별 PL·PM"}],
        text="\n".join(f"{line} [1]." for line in lines), final=True)
