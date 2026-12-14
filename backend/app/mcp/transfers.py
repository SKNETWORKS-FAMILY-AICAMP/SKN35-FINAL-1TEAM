"""MCP는 전송 정보를 반환하고 파일 바이트는 HTTP로 보낸다. 전송권은 Redis에만 둔다."""

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ServiceUnavailableError
from app.core.redis_keys import upload_key
from app.db.redis import redis_client
from app.documents.schemas import DocumentUploadResponse
from app.mcp.auth import MCPAccessPolicy, MCPIdentity, authenticate_mcp_transfer
from app.mcp_tokens.schemas import MCPScope

TRANSFER_TTL = 5 * 60
Direction = Literal["upload", "download"]
STATUS_TTL = 24 * 60 * 60


def transfer_key(direction: Direction, ticket: str) -> str:
    digest = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    return f"mcp:transfer:{direction}:{digest}"


async def issue_transfer(
    direction: Direction, identity: MCPIdentity, target_id: int
) -> tuple[str, datetime]:
    ticket = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(seconds=TRANSFER_TTL)
    record = {
        "token_id": identity.token_id,
        "user_id": identity.user.user_id,
        "company_id": identity.user.company_id,
        "target_id": target_id,
        "expires_at": expires_at.isoformat(),
    }
    if direction == "upload":
        record["upload_id"] = uuid4().hex
    try:
        async with redis_client.pipeline(transaction=True) as pipeline:
            pipeline.set(
                transfer_key(direction, ticket), json.dumps(record), ex=TRANSFER_TTL
            )
            if direction == "upload":
                pipeline.set(status_key(ticket), json.dumps(record), ex=STATUS_TTL)
            await pipeline.execute()
    except RedisError as exc:
        raise ServiceUnavailableError("파일 전송 정보를 저장할 수 없습니다.") from exc
    return ticket, expires_at


async def authorize_transfer(
    db: AsyncSession,
    direction: Direction,
    ticket: str,
    *,
    consume: bool = False,
    policy: MCPAccessPolicy | None = None,
) -> tuple[MCPIdentity, dict]:
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket) is None:
        raise NotFoundError("파일 전송 링크가 없거나 만료되었습니다.")
    key = transfer_key(direction, ticket)
    try:
        raw = await redis_client.get(key)
    except RedisError as exc:
        raise ServiceUnavailableError("파일 전송 정보를 조회할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("파일 전송 링크가 없거나 만료되었습니다.")
    record = json.loads(raw)
    scope = (
        MCPScope.DOCUMENTS_UPLOAD if direction == "upload" else MCPScope.DOCUMENTS_READ
    )
    identity = await authenticate_mcp_transfer(
        db, record["token_id"], required_scope=scope, policy=policy
    )
    if (
        identity.user.user_id != record["user_id"]
        or identity.user.company_id != record["company_id"]
    ):
        raise NotFoundError("파일 전송 링크를 사용할 수 없습니다.")
    # 파일 저장/스트리밍을 시작하기 전에 인증 갱신의 commit까지 확인한다.
    await db.commit()
    if direction == "upload" and consume:
        try:
            consumed = await redis_client.getdel(key)
        except RedisError as exc:
            raise ServiceUnavailableError("파일 전송을 시작할 수 없습니다.") from exc
        if consumed is None:
            raise NotFoundError("이미 사용했거나 만료된 업로드 링크입니다.")
    return identity, record


def status_key(ticket: str) -> str:
    return transfer_key("upload", ticket) + ":status"


async def get_upload_status(ticket: str, identity: MCPIdentity) -> dict:
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket) is None:
        raise NotFoundError("업로드 전송 기록을 찾을 수 없습니다.")
    try:
        raw = await redis_client.get(status_key(ticket))
        record = json.loads(raw) if raw is not None else None
        if record is None or (
            record["user_id"] != identity.user.user_id
            or record["company_id"] != identity.user.company_id
        ):
            raise NotFoundError("업로드 전송 기록을 찾을 수 없습니다.")
        uploaded = await redis_client.get(upload_key(record["upload_id"]))
        if uploaded is not None:
            saved = json.loads(uploaded)
            if (
                saved["user_id"] != record["user_id"]
                or saved["company_id"] != record["company_id"]
                or saved["project_id"] != record["target_id"]
            ):
                raise NotFoundError("업로드 전송 기록을 찾을 수 없습니다.")
            metadata = DocumentUploadResponse(
                upload_id=record["upload_id"],
                original_filename=saved["filename"],
                file_size=saved["file_size"],
            )
            return {
                "status": "uploaded",
                "project_id": record["target_id"],
                **metadata.model_dump(),
                "message": "파일을 임시 저장했습니다. 문서 분석·제출은 별도입니다.",
            }
        pending = await redis_client.exists(transfer_key("upload", ticket))
    except RedisError as exc:
        raise ServiceUnavailableError("업로드 상태를 확인할 수 없습니다.") from exc
    expired = datetime.fromisoformat(record["expires_at"]) <= datetime.now(UTC)
    return {
        "status": "expired"
        if expired
        else "awaiting_upload"
        if pending
        else "not_completed",
        "project_id": record["target_id"],
        "message": "업로드가 완료되지 않았습니다. 전송 실패·링크 만료 시 새 링크를 발급해주세요.",
    }
