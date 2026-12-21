"""규칙 기반 경미 변경 판정. 오판 시 승인·알림이 생략되므로 모호한 변경은 일반 절차로 보낸다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.pipeline.diff.diff import DocumentDiff, ParagraphRef, paragraph_refs
from app.pipeline.diff.three_way import OverwriteCheck
from app.pipeline.models import BlockKind, ParsedDocument
from app.pipeline.normalizing.normalize import (
    expression_key,
    normalize_text,
    technical_tokens,
)

MAX_TYPOS = 2  # 제출 전체에서 허용하는 오타 음절 수
_CELL = "\x01"
_ROW = "\x02"
_HEADER = "\x03"

# 의미가 명확한 일부 활용형만 허용한다. 받침 짝 자체는 의미 보존의 증거가 아니다.
_TYPO_WORDS = {
    "햇다": "했다", "햇고": "했고", "햇으며": "했으며", "햇습니다": "했습니다", "햇음": "했음",
    "보냇다": "보냈다", "보냇고": "보냈고", "보냇습니다": "보냈습니다", "보냇음": "보냈음",
}
_TYPO_PATTERN = re.compile(r"\b(?:" + "|".join(_TYPO_WORDS) + r")\b")
# '안는다'는 유효한 동사다. 부정 표현 '-지 안는다'처럼 문맥이 확인되는 경우만 허용한다.
_NEGATION_TYPO = re.compile(r"(?<=지 )안(?:는다|다|고|으면|습니다|음|으며|은)\b")


@dataclass(frozen=True)
class MinorCheck:
    is_minor: bool
    reason: str
    typos: int = 0

    def as_dict(self) -> dict:
        return {"is_minor": self.is_minor, "reason": self.reason, "typos": self.typos}


NEW_DOCUMENT = MinorCheck(False, "새 문서는 경미한 변경으로 보지 않습니다.")
OVERWRITE = MinorCheck(False, "기준 버전이 현재 HEAD와 달라 경미한 변경으로 보지 않습니다.")
NO_CHANGES = MinorCheck(False, "바뀐 내용이 없어 일반 절차로 진행합니다.")
NOT_MINOR = MinorCheck(False, "내용이 바뀌어 일반 절차로 진행합니다.")
UNRELIABLE = MinorCheck(False, "문서 형식 또는 파싱·비교 결과를 확인해야 하므로 일반 절차로 진행합니다.")
META_ONLY = MinorCheck(True, "표지·개정 이력의 비업무 정보만 바뀌었습니다.")
EXPRESSION_ONLY = MinorCheck(True, "확인된 공백·줄바꿈·문장 부호만 바뀌었습니다.")


def classify_minor(
    head: ParsedDocument | None,
    mine: ParsedDocument,
    diff: DocumentDiff | None,
    overwrite: OverwriteCheck | None = None,
) -> MinorCheck:
    """제출 전체가 경미한 변경인지 판단한다. 불완전한 비교로 자동 반영하지 않는다."""
    if head is None or diff is None:
        return NEW_DOCUMENT
    if overwrite is not None:
        return OVERWRITE
    if not diff.has_changes:
        return NO_CHANGES
    if (head.warnings or mine.warnings or diff.warnings or diff.ignored_moves
            or head.source_format != mine.source_format):
        return UNRELIABLE
    if any(not c.is_meta and any(ref.meta for ref in (c.old, c.new) if ref is not None) for c in diff.changes):
        return NOT_MINOR
    if _technical_tokens(head) != _technical_tokens(mine):
        return NOT_MINOR

    old, new = _groups(head), _groups(mine)
    if [key for key, _ in old] != [key for key, _ in new]:
        return NOT_MINOR
    typos = 0
    for (_, before), (_, after) in zip(old, new, strict=True):
        if len(before) != len(after):
            # 같은 구조의 연속 본문에서만 문단 분리·병합을 허용한다. 단어 경계는 유지한다.
            before, after = [" ".join(before)], [" ".join(after)]
        for left, right in zip(before, after, strict=True):
            count = _typos(expression_key(left), expression_key(right))
            if count is None:
                return NOT_MINOR
            typos += count
            if typos > MAX_TYPOS:
                return NOT_MINOR
    if typos:
        return MinorCheck(True, f"확인된 철자 {typos}자와 공백·문장 부호만 바뀌었습니다.", typos)
    return META_ONLY if all(c.is_meta for c in diff.changes) else EXPRESSION_ONLY


def _technical_tokens(doc: ParsedDocument) -> tuple[str, ...]:
    return tuple(token for ref in paragraph_refs(doc) if not ref.meta for token in technical_tokens(ref.norm))


def _groups(doc: ParsedDocument) -> list[tuple[tuple, list[str]]]:
    """같은 문맥의 연속 본문만 묶는다. 제목·목록·표는 각각 독립 비교 단위로 보존한다."""
    groups: list[tuple[tuple, list[str]]] = []
    for ref in paragraph_refs(doc):
        if ref.meta:
            continue
        block = doc.blocks[ref.order]
        signature = (
            block.kind,
            tuple(expression_key(normalize_text(h)) for h in ref.heading_path),
            ref.location.sheet,
            block.list_id,
            block.table_column_spans,
            ref.location.parent_table_cell,
        )
        if block.kind == BlockKind.PARAGRAPH and groups and groups[-1][0] == signature:
            groups[-1][1].append(ref.norm)
        else:
            groups.append((signature, [_ref_key(ref)]))
    return groups


def _ref_key(ref: ParagraphRef) -> str:
    if not ref.table_rows:
        return ref.norm
    header = _HEADER + _CELL.join(expression_key(normalize_text(c)) for c in ref.table_columns)
    rows = (
        _CELL.join(expression_key(normalize_text(cell or "")) for cell in row) + _ROW
        for row in ref.table_rows
    )
    return header + "".join(rows)


def _canonical_typos(text: str) -> str:
    text = _TYPO_PATTERN.sub(lambda match: _TYPO_WORDS[match[0]], text)
    return _NEGATION_TYPO.sub(lambda match: "않" + match[0][1:], text)


def _typos(old: str, new: str) -> int | None:
    if old == new:
        return 0
    if len(old) != len(new) or _canonical_typos(old) != _canonical_typos(new):
        return None
    return sum(a != b for a, b in zip(old, new, strict=True))
