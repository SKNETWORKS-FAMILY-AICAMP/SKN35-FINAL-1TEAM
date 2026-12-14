"""기존 웹 JWT로 본인의 OAuth 연결을 조회·폐기한다. 개인 토큰 발급 API는 없다."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Path, Query, Response

from app.auth.dependencies import CurrentUser
from app.core.exceptions import NotFoundError
from app.db.session import SessionDep
from app.mcp_auth import repository
from app.mcp_auth.schemas import MCPAuthResponse
from app.mcp_auth.tokens import ensure_active_user

router = APIRouter(prefix="/mcp-auth", tags=["mcp-auth"])


@router.get("", response_model=list[MCPAuthResponse])
async def list_connections(
    db: SessionDep,
    current_user: CurrentUser,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    ensure_active_user(current_user)
    response.headers["Cache-Control"] = "no-store"
    return await repository.list_owned(
        db, current_user.user_id, current_user.company_id, limit, offset
    )


@router.delete("/{token_id}", status_code=204)
async def disconnect(
    token_id: Annotated[int, Path(gt=0)], db: SessionDep, current_user: CurrentUser
):
    ensure_active_user(current_user)
    record = await repository.get_token_by_id(db, token_id)
    if (
        record is None
        or record.user_id != current_user.user_id
        or record.company_id != current_user.company_id
    ):
        raise NotFoundError("MCP 연결을 찾을 수 없습니다.")
    await repository.revoke_grant(db, record.grant_id, datetime.now(UTC))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
