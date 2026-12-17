"""
* 파싱 결과 개인정보 마스킹·인젝션 검사 (SEC-01·03, SUB-03): analyze()가 파싱 직후 부른다

마스킹 (mask_document)
- 탐지·토큰은 safety/pii (정규식, HMAC 토큰). 여기서는 블록의 어느 글에 적용할지만 정한다
- 화면·판정·LLM·캐시로 나가는 모든 글: text, context, heading_path, table_columns, table_rows,
  table_cells, table_reference_text. 하나라도 빠지면 diff 행(table_rows 등)으로 원문이 나간다
- 탐지 규칙은 정규화한 글 기준이라('010–1234–5678' 긴 대시, 전각 번호) 개인정보가 나온 글만
  정규화본에 토큰을 넣어 바꾼다. 나머지 글은 원문 그대로 (화면 모양 유지)
- 표 칸에서 열 이름을 근거로 찾은 값('주소' 열, '입금계좌' 열)은 같은 블록의 다른 글(행 문장 등)에서도 가린다.
  숫자가 있는 값만 (숫자 없는 값은 '주소' 같은 낱말 전체를 지울 수 있어서)
- 건수: 문서 안 서로 다른 값 수 (같은 번호가 표·문장에 여러 번 나와도 1건). 원래 값은 담지 않는다

인젝션 (find_injections)
- 원문(마스킹 전)으로 검사해야 숨은 문자(글 방향 뒤집기 등)가 보인다. 결과에는 규칙 이름과 위치만 남긴다
- 걸리면 분석을 멈춘다 (analyze.prepare가 InjectionBlocked). 영향 팀 판정 LLM에 들어가기 전에 막는다.
  제출자는 위치를 보고 문장을 지운 뒤 다시 올린다 (팀 결정 2026-12-04)
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

from app.pipeline.diff.diff import location_label, paragraph_refs
from app.pipeline.models import Block, ParsedDocument, TableCell
from app.pipeline.normalizing.detection_normalize import normalize_for_detection
from app.pipeline.normalizing.normalize import normalize_text
from app.safety.pii.detector import detect_pii
from app.safety.pii.masker import mask_pii
from app.safety.pii.models import PiiFinding
from app.safety.prompt_injection.detector import detect_injection

_DIGIT = re.compile(r"\d")


@dataclass(frozen=True)
class MaskReport:
    by_type: dict[str, int]     # {"PHONE": 2, "RRN": 1} 문서 안 서로 다른 값 수

    @property
    def total(self) -> int:
        return sum(self.by_type.values())


@dataclass(frozen=True)
class InjectionHit:
    rules: tuple[str, ...]      # "ignore_instructions", "hidden_char" …
    block_order: int
    location: str               # diff 위치 표시와 같은 형식


# 화면에 보일 규칙 이름 (safety/prompt_injection/patterns.py 규칙 + hidden_char)
INJECTION_RULE_LABEL = {
    "ignore_instructions": "기존 지시를 무시하라는 문장",
    "force_verdict": "영향 팀 판정을 바꾸라는 문장",
    "leak_prompt": "내부 지침을 보여 달라는 문장",
    "hidden_char": "눈에 보이지 않는 글자",
}


def injection_message(hits: list[InjectionHit] | tuple[InjectionHit, ...], limit: int = 3) -> str:
    """분석 실패 문구: 어디에 무엇이 있는지 (앞 limit곳 + 나머지 수)."""
    shown = [
        f"{h.location} ({', '.join(INJECTION_RULE_LABEL.get(r, r) for r in h.rules)})"
        for h in hits[:limit]
    ]
    more = f" 외 {len(hits) - limit}곳" if len(hits) > limit else ""
    return (
        "AI에게 내리는 지시로 보이는 문장이 있어 분석하지 않았습니다. "
        f"해당 문장을 지우고 다시 올려 주세요: {' / '.join(shown)}{more}"
    )


def mask_document(doc: ParsedDocument, key: str) -> tuple[ParsedDocument, MaskReport]:
    """개인정보를 토큰으로 바꾼 문서와 종류별 건수. key가 비면 ValueError (safety/pii)."""
    if not key:
        raise ValueError("마스킹 비밀 키가 비어 있습니다.")
    seen: set[tuple[str, str]] = set()
    blocks = tuple(_mask_block(b, key, seen) for b in doc.blocks)
    # 숨긴 행도 같은 토큰으로 가려야 보이는 행과 비교된다. 건수에는 넣지 않는다 (화면에 없는 값)
    hidden_seen: set[tuple[str, str]] = set()
    hidden = tuple(_mask_block(b, key, hidden_seen) for b in doc.hidden_blocks)
    if not seen and not hidden_seen:
        return doc, MaskReport({})
    counts = Counter(kind for kind, _ in seen)
    return replace(doc, blocks=blocks, hidden_blocks=hidden), MaskReport(dict(counts))


def find_injections(raw: ParsedDocument, masked: ParsedDocument) -> list[InjectionHit]:
    """인젝션 의심 문단. 검사는 원문(raw), 위치 표시는 마스킹본(masked)으로 (위치 글에 개인정보가 섞이지 않게)."""
    out = []
    for ref in paragraph_refs(masked):
        text = normalize_for_detection(raw.blocks[ref.order].text)
        rules = detect_injection(text.compact, text.has_hidden)
        if rules:
            out.append(InjectionHit(tuple(rules), ref.order, location_label(ref)))
    return out


class _BlockMasker:
    """블록 하나: 글마다 탐지 → 토큰. 열 이름 근거로 찾은 숫자 값은 블록 전체에서 가린다."""

    def __init__(self, key: str, seen: set[tuple[str, str]]) -> None:
        self.key = key
        self.seen = seen
        self.spread: dict[str, str] = {}     # 원래 값(정규화) → 토큰
        self.changed = False

    def first(self, text: str | None, context: str = "") -> str | None:
        """1차: 이 글에서 찾은 개인정보를 가린다 (없으면 원문 그대로)"""
        if not text:
            return text
        norm = normalize_text(text)
        found = detect_pii(norm, context)
        if not found:
            return text
        self.changed = True
        for f in found:
            value = norm[f.start:f.end]
            self.seen.add((f.type.value, re.sub(r"\W", "", value)))
            if _DIGIT.search(value):
                self.spread[value] = mask_pii(value, [PiiFinding(f.type, 0, len(value))], self.key)
        return mask_pii(norm, found, self.key)

    def second(self, text: str | None) -> str | None:
        """2차: 다른 글(표 칸 등)에서 찾은 값이 이 글에도 있으면 같이 가린다"""
        if not text or not self.spread:
            return text
        norm = normalize_text(text)
        if not any(value in norm for value in self.spread):
            return text
        for value in sorted(self.spread, key=len, reverse=True):
            norm = norm.replace(value, self.spread[value])
        return norm


def _mask_block(b: Block, key: str, seen: set[tuple[str, str]]) -> Block:
    m = _BlockMasker(key, seen)
    columns = b.table_columns
    text = m.first(b.text, b.context)
    context = m.first(b.context)
    headings = tuple(m.first(h) for h in b.heading_path)
    cols = tuple(m.first(c) for c in columns)
    rows = tuple(
        tuple(m.first(v, columns[i] if i < len(columns) else "") for i, v in enumerate(row))
        for row in b.table_rows
    )
    cells = tuple(
        replace(c, value=m.first(c.value, columns[c.column_indexes[0]]
                                 if c.column_indexes and c.column_indexes[0] < len(columns) else ""))
        for c in b.table_cells
    )
    reference = m.first(b.table_reference_text, b.context)
    if not m.changed:
        return b
    s = m.second
    return replace(
        b,
        text=s(text),
        context=s(context),
        heading_path=tuple(s(h) for h in headings),
        table_columns=tuple(s(c) for c in cols),
        table_rows=tuple(tuple(s(v) for v in row) for row in rows),
        table_cells=tuple(_cell(c, s) for c in cells),
        table_reference_text=s(reference),
    )


def _cell(c: TableCell, s) -> TableCell:
    value = s(c.value)
    return c if value is c.value else replace(c, value=value)
