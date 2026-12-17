"""
* 정규화 + 문단 해시 (finalize_blocks)

파서는 원문을 그대로 내고, 비교용 정규화는 여기서 한 번만 한다.
- 화면에 보여 줄 글자는 원문(Block.text)을 쓰고, 비교 키(Paragraph.text·hash)만 정규화한다.
- 서식·공백·줄바꿈·전각/반각 차이는 비교에서 같은 글자로 본다 (CHG-04: 텍스트 내용만 비교).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter

from app.pipeline.models import Block, Paragraph, ParsedDocument
from app.pipeline.normalizing.unicode_space import unify_spaces

# 따옴표·대시 모양 통일 (NFKC가 바꾸지 않는 것만)
_PUNCT = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "″": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    "\u2027": "·", "\u30fb": "·",
    # 한글 문서의 가운뎃점은 'ㆍ'(U+318D, NFKC 뒤 U+119E)로 쓰는 일이 많다 → '·'와 같은 글자로
    "\u318d": "·", "\u119e": "·",
})
# 위·아래 첨자 숫자: NFKC는 '10²'를 '102'로 바꿔 값이 달라 보이지 않게 만든다 → '10^2'로 남긴다
_SCRIPTS = str.maketrans(
    {**{chr(c): f"^{d}" for d, c in enumerate([0x2070, 0xB9, 0xB2, 0xB3, *range(0x2074, 0x207A)])},
     **{chr(0x2080 + d): f"_{d}" for d in range(10)}}
)
# '- 3 -', '3 / 10', 'Page 3' 같은 쪽 번호만 있는 줄 → 노이즈
_PAGE_NUMBER = re.compile(r"^(?:-\s*\d+\s*-|\d+\s*/\s*\d+|(?:page|p\.)\s*\d+(?:\s*/\s*\d+)?)$", re.IGNORECASE)
# 숫자만 있는 줄: PDF·PPTX에서는 쪽·슬라이드 번호가 본문에 섞여 나오므로 노이즈.
# 그 밖의 형식(HWP·DOCX·MD·TXT …)은 머리말·꼬리말을 따로 걸러서, 숫자만 있는 문단도 내용(예: 금액 '100')이다
_BARE_NUMBER = re.compile(r"^\d+$")
_BARE_NUMBER_NOISE_FORMATS = {"pdf", "pptx"}
# 표현 수정 판단용: 문장 부호·공백을 뺀 글자
_NON_WORD = re.compile(r"[\W_]+")
# 숫자 덩어리 (부호·소수점·시각·분수·날짜 구분자 포함). 이 안의 기호는 값이라 '표현 수정' 판단에서 지우지 않는다
# 음수 부호는 앞이 글자가 아닐 때만 ('FR-001'의 '-'는 구분자). 'v1.2'처럼 글자 뒤 숫자도 숫자로 본다
_NUMBER = re.compile(r"(?:(?<![\w.])-)?(?<![\d.])\d+(?:[.,:/]\d+)*")
_THOUSANDS = re.compile(r",(?=\d{3}(?!\d))")


def normalize_text(text: str) -> str:
    """비교 키. NFKC(전각 → 반각, 호환 문자 통일) → 따옴표·대시 통일 → 공백 통일."""
    return unify_spaces(unicodedata.normalize("NFKC", text.translate(_SCRIPTS)).translate(_PUNCT))


def content_key(norm: str) -> str:
    """문장 부호·공백까지 뺀 글자. 둘이 같으면 '표현 수정'(마침표·띄어쓰기만 다름).

    숫자 안의 기호는 남긴다: '1.5일'→'15일', '-5%'→'5%', '10:30'→'1030'은 값이 바뀐 것이다.
    천 단위 쉼표('1,000' = '1000')만 표현 차이로 본다.
    """
    parts = []
    pos = 0
    for m in _NUMBER.finditer(norm):
        parts.append(_NON_WORD.sub("", norm[pos:m.start()]).casefold())
        parts.append("\x00" + _THOUSANDS.sub("", m[0]) + "\x00")   # 숫자 경계 표시: '1 2' ≠ '12'
        pos = m.end()
    parts.append(_NON_WORD.sub("", norm[pos:]).casefold())
    return "".join(parts)


# 경미한 변경(표현 수정) 판단에서 지워도 되는 글자: 공백과 '뜻이 없는' 문장 부호만.
# 허용 목록이다. ○×△☑☐≤≥<>=+%*/|&@#₩$_ 처럼 값·조건·체크 표시가 되는 기호는 지우지 않는다
_EXPRESSION_IGNORABLE = re.compile(r"[\s.,;:!?·'\"`()\[\]{}〈〉《》「」『』【】…、。\-~]+")


def expression_key(norm: str) -> str:
    """'표현 수정'(경미한 변경) 비교 키: 공백·문장 부호만 뺀 글자. 둘이 같으면 표현만 바뀐 것이다.

    content_key와 다른 점 (경미 = 승인·알림 없이 바로 반영이라 더 보수적이다):
    - 기호는 허용 목록(_EXPRESSION_IGNORABLE)만 지운다. '지원 ○'→'지원 ×', '≤ 10'→'≥ 10', '5%'→'5'는 값이 바뀐 것이다
    - 대소문자를 구분한다. API 명세의 필드명('userId'→'userID')은 다른 값이다
    - 숫자 덩어리는 content_key와 같이 그대로 둔다 (천 단위 쉼표만 표현 차이)
    """
    parts = []
    pos = 0
    for m in _NUMBER.finditer(norm):
        parts.append(_EXPRESSION_IGNORABLE.sub("", _keep_marks(norm[pos:m.start()])))
        parts.append("\x00" + _THOUSANDS.sub("", m[0]) + "\x00")   # 숫자 경계 표시: '1 2' ≠ '12'
        pos = m.end()
    parts.append(_EXPRESSION_IGNORABLE.sub("", _keep_marks(norm[pos:])))
    return "".join(parts)


# 취소선 표시(~~…~~)는 문장 부호가 아니라 '삭제 표시'다 (26.11 합의: 취소선은 변경, diff 경계 X-06·X-08).
# '~'를 지우는 규칙에 같이 지워지면 취소선만 그은 제출이 경미한 변경이 되어 승인 없이 반영됐다
_STRIKE_MARK = "\x04"


def _keep_marks(text: str) -> str:
    return text.replace("~~", _STRIKE_MARK)


def text_hash(norm: str) -> str:
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def is_noise(norm: str, source_format: str | None = None) -> bool:
    """비교에서 뺄 추출 노이즈: 빈 문단, 쪽 번호만 있는 줄 (숫자만 있는 줄은 PDF·PPTX에서만)."""
    if not norm or _PAGE_NUMBER.match(norm):
        return True
    return source_format in _BARE_NUMBER_NOISE_FORMATS and bool(_BARE_NUMBER.match(norm))


def finalize_blocks(blocks: ParsedDocument | tuple[Block, ...] | list[Block]) -> list[Paragraph]:
    """Block 목록 → 비교 단위 Paragraph 목록.

    Paragraph.order는 원래 Block 목록의 위치(0부터)라서 blocks[order]로 원문·제목 경로를 찾을 수 있다.
    같은 글자가 여러 번 나오면 occurrence(1부터)로 구분한다. 노이즈도 지우지 않고 is_noise로 표시만 한다.

    ParsedDocument는 바뀌지 않는 객체라 결과를 문서에 붙여 두고 다시 쓴다 (분석 한 번에 diff·변경 보기·
    본문 해시가 같은 문서를 여러 번 부른다). 돌려주는 목록은 매번 새 list라 고쳐도 캐시는 그대로다.
    """
    if isinstance(blocks, ParsedDocument):
        doc = blocks
        cached = doc.__dict__.get(_PARAGRAPHS_CACHE)
        if cached is None:
            cached = tuple(_finalize(doc.blocks, doc.source_format))
            object.__setattr__(doc, _PARAGRAPHS_CACHE, cached)  # frozen이라 우회해 붙인다 (asdict·==에는 안 나옴)
        return list(cached)
    return _finalize(blocks, None)


# finalize_blocks 결과를 ParsedDocument에 붙여 두는 속성 이름 (dataclass 필드가 아니다)
_PARAGRAPHS_CACHE = "_paragraphs_cache"


def _finalize(blocks: tuple[Block, ...] | list[Block], source_format: str | None) -> list[Paragraph]:
    seen: Counter[str] = Counter()
    out: list[Paragraph] = []
    for order, block in enumerate(blocks):
        norm = normalize_text(block.text)
        h = text_hash(norm)
        seen[h] += 1
        out.append(Paragraph(order=order, text=norm, hash=h, occurrence=seen[h],
                             location=block.location, is_noise=is_noise(norm, source_format)))
    return out
