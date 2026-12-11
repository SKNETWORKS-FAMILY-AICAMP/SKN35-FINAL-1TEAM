from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from app.core.enums import YN
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.mcp.auth import MCPAccessPolicy, authenticate_mcp_user
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp_tokens.models import MCPPersonalToken
from app.mcp_tokens.schemas import MCPScope
from app.organizations.models import UserStatus


@pytest.mark.asyncio
async def test_pat_identifies_current_user_and_records_usage(database):
    raw, token_id = database.issue_token()
    identity = await authenticate_mcp_user(database.db, f"bEaReR {raw}")
    await database.db.commit()
    assert identity.user.user_id == 7
    assert identity.user.company_id == 3
    assert identity.token_id == token_id
    assert identity.scopes == frozenset({MCPScope.CONNECT})
    record = database.session.get(MCPPersonalToken, token_id)
    database.session.refresh(record)
    assert record.last_used_at is not None
    assert raw not in repr(identity)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Basic abc",
        "Bearer",
        "Bearer a b",
        "Bearer not-a-token",
        "Bearer heady_mcp_short",
        "Bearer " + "a" * 10000,
        "Bearer heady_mcp_" + "한" * 43,
    ],
)
async def test_malformed_credentials_never_query_database(header):
    db = AsyncMock()
    with pytest.raises(UnauthorizedError):
        await authenticate_mcp_user(db, header)
    db.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_well_formed_token_is_rejected(database):
    with pytest.raises(UnauthorizedError):
        await authenticate_mcp_user(database.db, "Bearer heady_mcp_" + "a" * 43)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state", ["expired", "revoked", "deleted-user", "moved-company"]
)
async def test_invalid_token_and_account_states_are_rejected(database, state):
    overrides = {}
    if state == "expired":
        overrides["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    elif state == "revoked":
        overrides["revoked_at"] = datetime.now(UTC)
    raw, _ = database.issue_token(**overrides)
    if state == "deleted-user":
        database.user.is_deleted = YN.Y
    elif state == "moved-company":
        database.user.company_id = 4
    database.session.commit()
    with pytest.raises(UnauthorizedError):
        await authenticate_mcp_user(database.db, f"Bearer {raw}")


@pytest.mark.asyncio
async def test_invited_account_is_forbidden(database):
    raw, _ = database.issue_token()
    database.user.status = UserStatus.INVITED
    database.session.commit()
    with pytest.raises(ForbiddenError):
        await authenticate_mcp_user(database.db, f"Bearer {raw}")


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [[], ["documents:read"], ["unknown:scope"]])
async def test_connect_scope_is_required_and_unknown_scopes_fail_closed(
    database, scopes
):
    raw, _ = database.issue_token(scopes=scopes)
    with pytest.raises(ForbiddenError):
        await authenticate_mcp_user(database.db, f"Bearer {raw}")


@pytest.mark.asyncio
async def test_required_operation_scope_cannot_be_escalated(database):
    raw, _ = database.issue_token()
    with pytest.raises(ForbiddenError):
        await authenticate_mcp_user(
            database.db, f"Bearer {raw}", required_scopes=[MCPScope.DOCUMENTS_UPLOAD]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("users", "companies", "allowed"),
    [
        (None, None, True),
        ({7}, {3}, True),
        ({7}, None, True),
        (None, {3}, True),
        ({8}, {3}, False),
        ({7}, {4}, False),
        (set(), None, False),
        (None, set(), False),
    ],
)
async def test_access_policy_restricts_pat_owner(database, users, companies, allowed):
    raw, _ = database.issue_token()
    policy = MCPAccessPolicy(allowed_user_ids=users, allowed_company_ids=companies)
    if allowed:
        identity = await authenticate_mcp_user(
            database.db, f"Bearer {raw}", policy=policy
        )
        assert identity.user.user_id == 7
    else:
        with pytest.raises(ForbiddenError):
            await authenticate_mcp_user(database.db, f"Bearer {raw}", policy=policy)


def test_policy_copies_mutable_input():
    ids = {7}
    policy = MCPAccessPolicy(allowed_user_ids=ids)
    ids.add(8)
    assert policy.allowed_user_ids == frozenset({7})


@pytest.mark.parametrize("ids", [{0}, {-1}, {True}, {"7"}])
def test_policy_rejects_invalid_configuration(ids):
    with pytest.raises(ValueError):
        MCPAccessPolicy(allowed_user_ids=ids)


@pytest.mark.asyncio
async def test_scope_guard_uses_verified_identity(database):
    raw, _ = database.issue_token()
    identity = await authenticate_mcp_user(database.db, f"Bearer {raw}")
    request = Request(
        {
            "type": "http",
            "headers": [],
            "state": {
                "mcp_user": identity.user,
                "mcp_identity": identity,
            },
        }
    )
    assert get_mcp_user(request).user_id == 7
    require_mcp_scopes(request, MCPScope.CONNECT)
    with pytest.raises(ForbiddenError):
        require_mcp_scopes(request, MCPScope.DOCUMENTS_UPLOAD)


def test_user_and_scope_guards_reject_unprotected_requests():
    request = Request({"type": "http", "headers": []})
    with pytest.raises(UnauthorizedError):
        get_mcp_user(request)
    with pytest.raises(UnauthorizedError):
        require_mcp_scopes(request, MCPScope.CONNECT)
