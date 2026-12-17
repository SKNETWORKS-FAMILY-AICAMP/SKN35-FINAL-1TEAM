from typing import Annotated

from fastapi import Path
from pydantic import Field

# DB의 id 컬럼(INTEGER)이 담을 수 있는 최댓값
# 이보다 큰 값은 DB 조회에서 500이 나므로 요청 검증에서 422로 막는다
INT4_MAX = 2_147_483_647

# 경로의 id (/users/{user_id} 등)
IdPath = Annotated[int, Path(ge=1, le=INT4_MAX)]

# 본문의 id
Id = Annotated[int, Field(ge=1, le=INT4_MAX)]
