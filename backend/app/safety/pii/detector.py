"""개인정보 탐지."""

import re

from app.safety.pii.models import PiiFinding, PiiType
from app.safety.pii.patterns import (
    ACCOUNT_KEYWORD,
    ADDRESS_HEADER,
    LABELED_ADDRESS,
    MASK_TOKEN,
    NOT_ACCOUNT_BEFORE,
    PATTERNS,
    PHONE_KEYWORD,
    URL_PATH_BEFORE,
)


def detect_pii(text: str, context: str = "") -> list[PiiFinding]:
    """글에서 개인정보 위치를 찾는다. 앞에서부터 순서대로, 서로 겹치지 않는다.

    context: 표 머리글처럼 글 밖에 있는 설명 (Block.context). 계좌번호 판단에 쓴다.
             글이 표 칸 하나이고 context가 "주소" 같은 머리글이면 칸 전체를 가린다.
    """
    found: list[PiiFinding] = []
    for pii_type, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(start < other.end and other.start < end for other in found):
                continue
            if pii_type is not PiiType.ADDRESS and URL_PATH_BEFORE.search(text[max(0, start - 200):start]):
                continue    # API·URL 경로 속 숫자 (가리면 경로가 깨져 엔티티도 사라진다)
            if pii_type is PiiType.PHONE and _is_placeholder(match.group()):
                continue    # 형식 예시 "010-0000-0000"
            if pii_type is PiiType.ACCOUNT and not _is_account(text, start, end, context):
                continue
            if pii_type is PiiType.PHONE and _is_bare_landline(match.group()) and not _near(PHONE_KEYWORD, text, start, end, context):
                continue
            found.append(PiiFinding(pii_type, start, end))
    # 낱말·머리글로 찾은 주소는 범위가 넓으므로, 이미 찾은 번호들을 뺀 나머지를 가린다.
    labeled = [match.span("value") for match in LABELED_ADDRESS.finditer(text)]
    if ADDRESS_HEADER.fullmatch(context.strip()) and text.strip():
        labeled = [(0, len(text))]
    if labeled:
        others = [item for item in found if item.type is not PiiType.ADDRESS]
        tokens = [PiiFinding(PiiType.ADDRESS, *match.span()) for match in MASK_TOKEN.finditer(text)]
        wide: list[PiiFinding] = []
        for start, end in labeled:
            wide.extend(_around(text, start, end, others + tokens))
        found = others + wide + [
            item for item in found
            if item.type is PiiType.ADDRESS and not any(_overlaps(item, other) for other in wide)
        ]
    return sorted(found, key=lambda finding: finding.start)


def _overlaps(a: PiiFinding, b: PiiFinding) -> bool:
    return a.start < b.end and b.start < a.end


def _around(text: str, start: int, end: int, taken: list[PiiFinding]) -> list[PiiFinding]:
    """[start, end)에서 taken 구간을 뺀 주소 조각들."""
    pieces = []
    for item in sorted(taken, key=lambda finding: finding.start):
        if item.start < end and start < item.end:
            pieces.append((start, item.start))
            start = item.end
    pieces.append((start, end))
    return [
        PiiFinding(PiiType.ADDRESS, left, right)
        for left, right in pieces
        if any(char.isalnum() for char in text[left:right])
    ]


def _is_account(text: str, start: int, end: int, context: str) -> bool:
    digits = sum(char.isdigit() for char in text[start:end])
    if NOT_ACCOUNT_BEFORE.search(text[max(0, start - 15):start]):
        return False
    return 10 <= digits <= 16 and _near(ACCOUNT_KEYWORD, text, start, end, context)


def _is_placeholder(value: str) -> bool:
    """산출물의 형식 예시 "010-0000-0000", "02-000-0000": 국번·가입자 번호(끝 7자리)가 한 숫자 반복이면 실제 번호가 아니다."""
    tail = "".join(char for char in value if char.isdigit())[-7:]
    return len(set(tail)) == 1


def _is_bare_landline(value: str) -> bool:
    return value.isdigit() and not value.startswith("01")


def _near(keyword: re.Pattern[str], text: str, start: int, end: int, context: str) -> bool:
    return keyword.search(f"{context}\n{text[max(0, start - 30):end + 15]}") is not None
