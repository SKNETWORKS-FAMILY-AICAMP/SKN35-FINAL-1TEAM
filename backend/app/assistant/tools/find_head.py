"""HEAD(승인된 최신본) 문서 찾기."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools.base import ToolArgs, ToolResult, build_result, format_kst
from app.documents import repository as doc_repo
from app.organizations.models import User


async def find_head(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    # 권한(멤버·회사·팀 내부) 조건은 list_head_documents에 있다
    rows = await doc_repo.list_head_documents(db, user, project_id)
    if args.document_name:
        keyword = args.document_name.lower()
        rows = [row for row in rows if keyword in row[1].name.lower()]
    if args.team == "mine":
        if team_id is None:
            return ToolResult(text="소속 팀이 없어 '우리 팀' 문서를 고를 수 없습니다. 문서 이름으로 물어봐 주세요.", empty=True)
        rows = [row for row in rows if row[1].project_team_id == team_id]

    lines = []
    for document, version, team_name, owner, pending in rows:
        sentence = (
            f"{version.name}: HEAD v{version.version_number} ({team_name or 'PM 문서'}, "
            f"담당 {owner}, 반영 {format_kst(version.created_at)})"
        )
        if pending:
            sentence += " · 승인 대기 중인 새 버전이 있지만 답변 근거는 HEAD입니다"
        lines.append((
            sentence,
            {"doc": version.name, "version": f"HEAD v{version.version_number}", "section": "문서 정보"},
            {"document_id": document.document_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number,
             "team": team_name, "owner": owner, "pending": bool(pending)},
        ))

    scope = "우리 팀" if args.team == "mine" else "열람할 수 있는"
    return build_result(
        intro=f"{scope} HEAD 문서는 {len(lines)}건입니다.",
        lines=lines, total=len(lines),
        empty_text=f"{scope} HEAD 문서 중 조건에 맞는 문서가 없습니다.",
    )
