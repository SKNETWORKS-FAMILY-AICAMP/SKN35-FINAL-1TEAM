"""
* 제목 감지 (HWP·HWPX 공통)
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

Block = dict[str, Any]

# (이름, 정규식) — 위에 있을수록 상위 제목
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("편", re.compile(r"^제\s*\d+\s*편(\s|$)")),
    ("장", re.compile(r"^제\s*\d+\s*장(\s|$)")),
    ("절", re.compile(r"^제\s*\d+\s*절(\s|$)")),
    ("관", re.compile(r"^제\s*\d+\s*관(\s|$)")),
    ("로마숫자", re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*[.\s]")),
    ("숫자", re.compile(r"^\d{1,2}\.\s")),           # 1. (1.5 같은 소수는 뒤에 공백이 없어 제외)
    ("숫자.숫자", re.compile(r"^\d{1,2}\.\d{1,2}\.?\s")),  # 1.1 / 1.1.
    ("숫자)", re.compile(r"^\d{1,2}\)\s")),
    ("한글", re.compile(r"^[가나다라마바사아자차카타파하]\.\s")),
    ("한글)", re.compile(r"^[가나다라마바사아자차카타파하]\)\s")),
    ("(숫자)", re.compile(r"^\(\d{1,2}\)\s")),
    ("(한글)", re.compile(r"^\([가나다라마바사아자차카타파하]\)\s")),
]
_RANK = {name: i for i, (name, _) in enumerate(_PATTERNS)}
_LEGAL = {"편", "장", "절", "관"}

_MAX_TITLE_LEN = 60
# 문장으로 끝나면 제목이 아니다 ("…했다", "…입니다.", "…함.")
# "요·음·함"은 마침표가 있을 때만 문장으로 본다 ("1. 개요"는 제목)
_SENTENCE_END = re.compile(r"다\.?$|(요|음|함|임|됨)\.$|[.!?。]$")


def heading_kind(text: str) -> str | None:
    """제목 모양이면 그 이름(예: '장', '숫자'), 아니면 None."""
    t = text.strip()
    if not t or len(t) > _MAX_TITLE_LEN or "\n" in t:
        return None
    for name, pat in _PATTERNS:
        if pat.match(t):
            body = pat.sub("", t, count=1).strip()
            if not body or _SENTENCE_END.search(body):
                return None
            return name
    return None


def keep_prominent(blocks: list[Block]) -> None:
    """굵고 본문보다 작지 않은 문단에 emphasis(글자 크기)를 붙인다 → apply_headings가 제목 후보로 본다.

    파서가 문단에 _size(글자 크기, 문서 안에서 비교만 하므로 단위는 파서마다 같기만 하면 된다)와
    _bold(문단 글자가 모두 굵은가)를 넣어 두면 여기서 떼어 낸다.
    본문 크기 = 굵지 않은 문단에서 가장 많이 쓴 크기. 굵지 않은 문단이 없으면 단서가 없어 붙이지 않는다.
    """
    plain = Counter(b["_size"] for b in blocks if "_size" in b and not b["_bold"])
    body = plain.most_common(1)[0][0] if plain else None
    for b in blocks:
        size, bold = b.pop("_size", None), b.pop("_bold", False)
        if body is not None and bold and size is not None and size >= body:
            b["emphasis"] = size


def _emphasis_kind(block: Block) -> str | None:
    """글자 모양(굵게·큰 글자)으로 강조된 짧은 문단 → '강조:크기'. 문장으로 끝나면 제목이 아니다."""
    size = block.get("emphasis")
    t = block.get("text", "").strip()
    if size is None or not t or len(t) > _MAX_TITLE_LEN or "\n" in t or _SENTENCE_END.search(t):
        return None
    return f"강조:{size}"


def _rank(kind: str) -> int:
    """패턴 제목이 먼저, 그다음 강조 문단(글자가 클수록 상위)"""
    if kind.startswith("강조:"):
        return len(_PATTERNS) + 100000 - int(kind.split(":")[1])
    return _RANK[kind]


def _is_body(block: Block) -> bool:
    return block.get("locator", {}).get("kind", "paragraph") == "paragraph"


def apply_headings(blocks: list[Block]) -> list[Block]:
    """제목을 찾고(필요하면) 모든 블록의 heading_path를 채운다. 블록을 그 자리에서 고치고 그대로 돌려준다."""
    has_style_heading = any(b["type"] == "heading" for b in blocks)

    if not has_style_heading:
        found = [
            (b, kind)
            for b in blocks
            if b["type"] == "paragraph" and _is_body(b)
            and (kind := heading_kind(b.get("text", "")) or _emphasis_kind(b)) is not None
        ]
        # 법령 문서(편·장·절·관이 있음)에서 "1." "가."는 조 아래 호·목(목록)이지 제목이 아니다
        if any(kind in _LEGAL for _, kind in found):
            found = [(b, kind) for b, kind in found if kind in _LEGAL]
        present = sorted({kind for _, kind in found}, key=_rank)
        level_of = {kind: i + 1 for i, kind in enumerate(present)}
        for b, kind in found:
            b["type"] = "heading"
            b["level"] = level_of[kind]
            b["heading_source"] = "emphasis" if kind.startswith("강조:") else "pattern"

    stack: list[tuple[int, str]] = []  # (단계, 제목) — 단계가 건너뛰어도(1 → 4) 형제가 부모로 끼지 않게
    for b in blocks:
        b.pop("emphasis", None)
        if b["type"] == "heading":
            while stack and stack[-1][0] >= b["level"]:
                stack.pop()
            b["heading_path"] = [t for _, t in stack]
            stack.append((b["level"], b["text"]))
        else:
            b["heading_path"] = [t for _, t in stack]
    return blocks
