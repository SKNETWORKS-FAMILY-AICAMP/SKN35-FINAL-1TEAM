"""라우터 함수에 붙여 성공한 요청만 감사 로그로 남기는 데코레이터.

    @router.post("/approve-document", ...)
    @audited(record_approve)
    async def approve_document(db: SessionDep, current_user: CurrentUser, ...): ...

- 라우터 함수가 정상 반환한 뒤에 기록한다 (실패한 요청은 남기지 않음).
- 기록은 요청과 같은 DB 세션에 넣고, SessionDep이 응답 전에 commit한다.
  그래서 기록에 실패하면 응답(파일 포함)도 나가지 않는다.
- 라우터 함수는 db·current_user를 이 이름의 인자로 받아야 한다.
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.organizations.models import User

# (db, 로그인 사용자, 라우터 함수 인자, 라우터 반환값) → 기록
Recorder = Callable[[AsyncSession, User, dict[str, Any], Any], Awaitable[None]]


def audited(recorder: Recorder):
    def decorate(endpoint):
        @functools.wraps(endpoint)  # FastAPI가 원래 함수의 인자(의존성)를 그대로 읽는다
        async def wrapper(*args, **kwargs):
            result = await endpoint(*args, **kwargs)
            try:
                await recorder(kwargs["db"], kwargs["current_user"], kwargs, result)
            except Exception:
                # 파일 응답은 보내지 않으므로 열어둔 저장소 정리 작업을 여기서 돌린다
                if isinstance(result, Response) and result.background is not None:
                    await result.background()
                raise
            return result

        return wrapper

    return decorate
