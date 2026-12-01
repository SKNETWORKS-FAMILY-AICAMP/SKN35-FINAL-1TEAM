import asyncio
import json

import jwt
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from app.core.security import decode_token
from app.db.session import SessionLocal
from app.notifications.manager import manager
from app.organizations import repository as user_repo

router = APIRouter()


async def _authenticate(websocket: WebSocket) -> int | None:
    """접속 후 10초 내 첫 메시지로 access token을 받고 활성 사용자를 확인한다.

    첫 메시지: {"type": "auth", "token": "<access_token>"}
    토큰을 URL에 포함하지 않아 접속 URL 로그에 남기지 않는다.
    """
    try:
        message = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        if not isinstance(message, dict) or message.get("type") != "auth":
            return None
        token = message.get("token")
        if not isinstance(token, str):
            return None
        user_id = decode_token(token, "access")
    except (
        TimeoutError,
        json.JSONDecodeError,
        jwt.InvalidTokenError,
        ValueError,
        TypeError,
    ):
        return None

    # 웹소켓이 열려 있는 동안 DB 세션을 계속 점유하지 않는다.
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, user_id)
        return user.user_id if user is not None else None


@router.websocket("/ws")
async def notifications_websocket(websocket: WebSocket) -> None:
    """인증 → 연결 등록 → 수신 대기 → 연결 해제.

    알림은 service.send_notification()을 통해 서버에서 전송한다.
    TODO: 장시간 연결의 토큰 만료·재인증 정책 확정.
    """
    await websocket.accept()
    user_id = None
    try:
        user_id = await _authenticate(websocket)
        if user_id is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        await websocket.send_json({"type": "connected"})
        manager.connect(user_id, websocket)
        while True:
            # 현재는 서버 → 클라이언트 알림만 지원. 수신은 연결 종료 감지용.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        if user_id is not None:
            manager.disconnect(user_id, websocket)
