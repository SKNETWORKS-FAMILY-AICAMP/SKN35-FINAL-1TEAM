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
    "·": "·", "‧": "·", "・": "·",
})
# '- 3 -', '3 / 10', 'Page 3' 같은 쪽 번호만 있는 줄 → 노이즈
_PAGE_NUMBER = re.compile(r"^(?:-\s*\d+\s*-|\d+\s*/\s*\d+|(?:page|p\.)\s*\d+(?:\s*/\s*\d+)?|\d+)$", re.IGNORECASE)
# 표현 수정 판단용: 문장 부호·공백을 뺀 글자
_NON_WORD = re.compile(r"[\W_]+")


def normalize_text(text: str) -> str:
    """비교 키. NFKC(전각 → 반각, 호환 문자 통일) → 따옴표·대시 통일 → 공백 통일."""
    return unify_spaces(unicodedata.normalize("NFKC", text).translate(_PUNCT))


def content_key(norm: str) -> str:
    """문장 부호·공백까지 뺀 글자. 둘이 같으면 '표현 수정'(마침표·띄어쓰기만 다름)."""
    return _NON_WORD.sub("", norm).casefold()


def text_hash(norm: str) -> str:
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def is_noise(norm: str) -> bool:
    """비교에서 뺄 추출 노이즈: 빈 문단, 쪽 번호만 있는 줄."""
    return not norm or bool(_PAGE_NUMBER.match(norm))


def finalize_blocks(blocks: ParsedDocument | tuple[Block, ...] | list[Block]) -> list[Paragraph]:
    """Block 목록 → 비교 단위 Paragraph 목록.

    Paragraph.order는 원래 Block 목록의 위치(0부터)라서 blocks[order]로 원문·제목 경로를 찾을 수 있다.
    같은 글자가 여러 번 나오면 occurrence(1부터)로 구분한다. 노이즈도 지우지 않고 is_noise로 표시만 한다.
    """
    if isinstance(blocks, ParsedDocument):
        blocks = blocks.blocks
    seen: Counter[str] = Counter()
    out: list[Paragraph] = []
    for order, block in enumerate(blocks):
        norm = normalize_text(block.text)
        h = text_hash(norm)
        seen[h] += 1
        out.append(Paragraph(order=order, text=norm, hash=h, occurrence=seen[h],
                             location=block.location, is_noise=is_noise(norm)))
    return out
