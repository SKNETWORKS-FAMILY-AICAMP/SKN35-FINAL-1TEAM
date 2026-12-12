from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.mcp_tokens import service
from app.mcp_tokens.schemas import MCPTokenCreate, MCPTokenCreated, MCPTokenResponse

router = APIRouter(prefix="/mcp-tokens", tags=["mcp-tokens"])


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


@router.post("", response_model=MCPTokenCreated, status_code=status.HTTP_201_CREATED)
async def create_personal_token(
    body: MCPTokenCreate, db: SessionDep, current_user: CurrentUser, response: Response
):
    """웹 로그인 JWT로 본인의 MCP 전용 토큰을 발급한다. 원문은 이 응답에만 표시한다."""
    _no_store(response)
    return await service.create_personal_token(db, current_user, body)


@router.get("", response_model=list[MCPTokenResponse])
async def list_personal_tokens(
    db: SessionDep,
    current_user: CurrentUser,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """본인의 토큰 메타데이터만 조회한다. 원문과 해시는 반환하지 않는다."""
    _no_store(response)
    return await service.list_personal_tokens(
        db, current_user, limit=limit, offset=offset
    )


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_personal_token(
    token_id: Annotated[int, Path(gt=0)], db: SessionDep, current_user: CurrentUser
):
    """본인의 토큰을 폐기한다. 이미 폐기한 본인 토큰도 204를 반환한다."""
    await service.revoke_personal_token(db, current_user, token_id)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"}
    )
