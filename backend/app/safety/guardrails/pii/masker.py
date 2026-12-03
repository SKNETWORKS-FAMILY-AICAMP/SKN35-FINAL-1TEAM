"""개인정보 마스킹.

같은 값은 같은 토큰이 되므로 문서 비교에서 가짜 변경이 생기지 않고, 값이 바뀌면 변경으로 잡힌다.
토큰 ↔ 원본 대응표는 만들지 않는다.

사용:
    findings = detect_pii(text, context)
    masked = mask_pii(text, findings, key)     # "[PHONE_1a2b3c4d]"
"""

import hashlib
import hmac
import re
from collections.abc import Iterable

from app.safety.guardrails.pii.models import PiiFinding, PiiType


def mask_pii(text: str, findings: Iterable[PiiFinding], key: str) -> str:
    """findings는 detect_pii의 결과(서로 겹치지 않음). key는 서버 비밀 키."""
    if not key:
        raise ValueError("마스킹 비밀 키가 비어 있습니다.")
    # 뒤에서부터 바꿔야 앞쪽 위치가 밀리지 않는다.
    for finding in sorted(findings, key=lambda item: item.start, reverse=True):
        # 띄어쓰기·구분 기호만 다른 같은 값은 같은 토큰이 되게 한다.
        value = re.sub(r"[\s\-.(),/_]", "", text[finding.start:finding.end])
        if finding.type is PiiType.PHONE:
            value = re.sub(r"^\+820?", "0", value)     # +82-10-… 과 010-… 은 같은 번호
        digest = hmac.new(key.encode(), f"{finding.type.value}:{value}".encode(), hashlib.sha256).hexdigest()
        text = f"{text[:finding.start]}[{finding.type.value}_{digest[:8]}]{text[finding.end:]}"
    return text
