import logging
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)


class ConnectionManager:
    """사용자별 연결 관리. 같은 사용자의 여러 탭·기기 접속을 허용한다.

    현재 프로세스의 연결만 관리한다. 여러 worker/서버에서는 Redis Pub/Sub 등으로
    이벤트를 공유하고 각 프로세스가 자신의 연결에 전송하도록 확장해야 한다.
    """

    def __init__(self) -> None:
        self._connections: dict[int, set[WebSocket]] = {}

    def connect(self, user_id: int, websocket: WebSocket) -> None:
        """accept 및 인증이 끝난 연결만 등록한다."""
        self._connections.setdefault(user_id, set()).add(websocket)

    def disconnect(self, user_id: int, websocket: WebSocket) -> None:
        connections = self._connections.get(user_id)
        if connections is None:
            return
        connections.discard(websocket)
        if not connections:
            self._connections.pop(user_id, None)

    async def send_to_user(self, user_id: int, event: dict[str, Any]) -> int:
        """사용자의 모든 연결에 전송하고 성공한 연결 수를 반환한다."""
        sent_count = 0
        for websocket in tuple(self._connections.get(user_id, ())):
            try:
                await websocket.send_json(event)
                sent_count += 1
            except (WebSocketDisconnect, RuntimeError, OSError):
                self.disconnect(user_id, websocket)
                logger.info("알림 전송 중 연결 종료: user_id=%s", user_id)
        return sent_count


manager = ConnectionManager()
