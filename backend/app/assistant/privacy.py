"""챗봇 입력의 개인정보 마스킹.

질문은 의도 분류·검색어·답변·근거 확인 LLM과 LangSmith로 나간다. 그래프에 넣기 전에 한 번 가리면 어디로도 원문이 나가지 않는다.
문서와 같은 탐지 규칙·키를 써서, 같은 값은 문서 속 토큰과 같은 토큰이 된다 (전화번호로 물어도 문서를 찾는다).
탐지 대상은 safety.pii(주민등록번호·전화번호·계좌번호·주소)에 이메일을 더한 것이다. 문장 속 사람 이름은 가리지 않는다.
이메일은 문서에서 가리지 않으므로 여기서만 가린다 (이메일 주소로는 문서를 찾지 못한다).
"""

from __future__ import annotations

import hashlib
import hmac
import re

from app.core.config import settings
from app.pipeline.normalizing.normalize import normalize_text
from app.safety.pii.detector import detect_pii
from app.safety.pii.masker import mask_pii

# 뒤에 조사가 붙어도("a@b.com으로") 주소까지만 잡는다
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")


def _mask_emails(text: str, key: str) -> str:
    def token(match: re.Match[str]) -> str:
        digest = hmac.new(key.encode(), f"EMAIL:{match.group().lower()}".encode(), hashlib.sha256).hexdigest()
        return f"[EMAIL_{digest[:8]}]"

    return _EMAIL.sub(token, text)


def mask_text(text: str) -> str:
    """개인정보를 토큰("[PHONE_1a2b3c4d]")으로 바꾼다. 없으면 원문 그대로."""
    normalized = normalize_text(text)
    # 마스킹 키가 없는 환경에서도 원문을 내보내지 않는다 (이때는 문서 토큰과 맞지 않는다)
    key = settings.PII_MASK_KEY or settings.JWT_SECRET_KEY
    # 이메일 먼저: 아이디가 전화번호인 주소("01012345678@…")가 반만 가려지지 않게
    masked = _mask_emails(normalized, key)
    masked = mask_pii(masked, detect_pii(masked), key)
    return text if masked == normalized else masked


def graph_input(question: str, history: list[dict]) -> dict:
    """그래프 입력. 질문과 앞 대화(질문·답)의 개인정보를 가린다."""
    return {
        "question": mask_text(question.strip()),
        "history": [
            {**turn, "question": mask_text(turn["question"]), "answer": mask_text(turn["answer"])}
            for turn in history
        ],
    }
