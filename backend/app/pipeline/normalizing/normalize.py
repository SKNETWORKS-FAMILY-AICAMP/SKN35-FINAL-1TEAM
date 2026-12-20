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

from app.pipeline.models import Block, BlockKind, Paragraph, ParsedDocument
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
# 페이지·슬라이드 번호는 파서가 머리글/꼬리글과 번호 placeholder를 제거한다.
# 남은 본문에서는 실제 페이지 번호와 일치하는 명시적인 영문 페이지 표기만 걸러낸다.
_PAGE_NUMBER = re.compile(r"(?:page|p\.)\s*(\d+)(?:\s*/\s*\d+)?", re.IGNORECASE)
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


# 독립적인 영문 식별자도 경로·필드·구두점 및 토큰 경계를 함께 검사한다.
_TECHNICAL_TOKEN = re.compile(r"[A-Za-z0-9_./:{}\[\]()+%*|&@#\-~?!,;='\"`\\]+")
_TOPIC_COMMA = re.compile(r"\b(기준은|조건은|대상은|시간은|방식은|정책은),(?=\s)")
_NUMERIC_RANGE_SPACE = re.compile(r"(?<=\d)\s*(~)\s*(?=\d)")
_MONEY_GROUP = re.compile(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?=\s*(?:[천만억조]?원)(?=$|[^가-힣]|입니다|이다|이며|을|를|은|는|이상|이하|부터|까지|으로))")
_KOREAN_FINAL_PERIOD = re.compile(r"(?<=[가-힣])[.。]$")
_PROSE_ACRONYM_PERIOD = re.compile(r"(?<=[가-힣] )(API|UI|UX|QA|DB|SQL|HTTP|HTTPS|URL|JSON|CSV|PDF)[.。]$")


def _cosmetic_text(norm: str) -> str:
    # 문장 마지막에 붙은 마침표와 주제 조사 뒤 쉼표만 안전한 표현 차이로 허용한다.
    text = _KOREAN_FINAL_PERIOD.sub("", norm)
    text = _PROSE_ACRONYM_PERIOD.sub(r"\1", text)
    text = _TOPIC_COMMA.sub(r"\1", text)
    text = _NUMERIC_RANGE_SPACE.sub(r"\1", text)
    return _MONEY_GROUP.sub(lambda match: match[0].replace(",", ""), text)


def technical_tokens(norm: str) -> tuple[str, ...]:
    return tuple(token for token in _TECHNICAL_TOKEN.findall(_cosmetic_text(norm)) if re.search(r"[A-Za-z]", token))


def expression_key(norm: str) -> str:
    """보수적인 표현 비교 키. 값·조건·질문·수식과 단어 경계를 보존한다.

    정규화한 공백 수/종류, 확인된 문장부호만 허용한다. 숫자 목록의 쉼표와 금액의 천 단위 쉼표는 구분한다.
    """
    return _cosmetic_text(unify_spaces(norm))


def text_hash(norm: str) -> str:
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def is_noise(norm: str, source_format: str | None = None, *, block: Block | None = None) -> bool:
    """빈 문단과 실제 위치가 확인된 명시적 페이지 번호만 제외한다."""
    if not norm:
        return True
    if (not block or block.kind != BlockKind.PARAGRAPH or block.heading_path or block.context
            or source_format not in {"pdf", "pptx"}):
        return False
    match = _PAGE_NUMBER.fullmatch(norm)
    page = block.location.page if source_format == "pdf" else block.location.slide
    return bool(match and page is not None and match[1] == str(page))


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
                             location=block.location, is_noise=is_noise(norm, source_format, block=block)))
    return out
