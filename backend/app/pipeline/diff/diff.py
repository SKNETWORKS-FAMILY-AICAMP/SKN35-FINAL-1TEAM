"""
* 문단 diff (CHG-04): 이전 버전(HEAD) 대비 추가·삭제·수정·이동 문단

- 비교는 정규화한 글자(finalize_blocks)로만 한다. 서식·공백·전각 차이는 변경이 아니다.
- 순서: ① 같은 글자 문단을 순서대로 맞춤(LCS) ② 남은 것 중 같은 글자 → 이동
        ③ 같은 구간에서 비슷한 문단끼리 → 수정 ④ 나머지 → 추가·삭제
- PDF·PPTX는 추출 순서가 흔들리므로 같은 페이지·슬라이드 안의 이동은 변경으로 보지 않는다.
- 문단별 변경자 매핑은 백엔드 몫이다 (pipeline은 이전/이후 문단 짝만 돌려준다).
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from enum import Enum

from app.pipeline.models import (
    ROW_AFTER,
    ROW_BEFORE,
    ROW_ITEM,
    ROW_LOCATION,
    ROW_TYPE,
    Block,
    BlockKind,
    Location,
    ParsedDocument,
)
from app.pipeline.normalizing.normalize import (
    content_key,
    expression_key,
    finalize_blocks,
    normalize_text,
)

SIMILARITY = 0.5           # 이 이상 비슷하면 '수정', 아니면 삭제+추가
_UNSTABLE_ORDER = {"pdf", "pptx"}


class ChangeType(str, Enum):
    ADDED = "added"         # 추가
    DELETED = "deleted"     # 삭제
    MODIFIED = "modified"   # 수정 (값 변경)
    MOVED = "moved"         # 이동 (글자 같음, 순서만 바뀜)


@dataclass(frozen=True)
class ParagraphRef:
    """diff에 나온 문단 하나 (원문 기준)."""
    order: int                      # Block 목록 위치 (0부터)
    text: str                       # 원문
    norm: str                       # 비교에 쓴 정규화 글자
    hash: str
    occurrence: int
    location: Location
    heading_path: tuple[str, ...]
    context: str = ""               # 표 열 이름 등
    table_columns: tuple[str, ...] = ()
    table_rows: tuple[tuple[str | None, ...], ...] = ()
    meta: bool = False              # 표지·개정 이력 (문서 버전·상태 등, 내용 변경이 아님)
    para_no: int | None = None      # 같은 제목 아래 몇 번째 문단인지 (1부터, 표가 아닌 문단만)
    history: bool = False           # 검증된 개정 이력 표의 항목

    @property
    def row_key(self) -> str:
        """표 행의 첫 열 값 (예: FR-003). 표가 아니면 빈 글자."""
        for row in self.table_rows:
            if row and row[0]:
                return " ".join(row[0].split())
        return ""


@dataclass(frozen=True)
class Segment:
    """문단 안 변경 구간 (화면 강조용). op: equal | insert | delete | replace"""
    op: str
    old: str
    new: str


@dataclass(frozen=True)
class CellChange:
    """표 행 안에서 바뀐 칸 하나 (정답 시트의 '항목·이전 값·이후 값')."""
    column: str
    old: str
    new: str
    # 문단 위치의 행 키 대신 쓸 행 이름. 묶음 행(세로 병합으로 묶인 여러 행)에서 실제로 바뀐 행('3.10'),
    # 묶음 전체에 걸친 병합 칸('3.1~3.10'), 첫 칸이 빈 소계 행('소계(설계)'). 보통 행은 빈 글자
    row: str = ""


@dataclass(frozen=True)
class Change:
    type: ChangeType
    old: ParagraphRef | None        # 삭제·수정·이동: 이전 문단
    new: ParagraphRef | None        # 추가·수정·이동: 이후 문단
    similarity: float | None = None
    trivial: bool = False           # 문장 부호·띄어쓰기만 다름 (표현 수정)
    segments: tuple[Segment, ...] = ()
    cells: tuple[CellChange, ...] = ()  # 표 행이면 바뀐 칸들

    @property
    def is_meta(self) -> bool:
        # 업무 본문과 문서정보 사이의 이동·수정은 판정에서 누락하면 안 된다.
        refs = tuple(ref for ref in (self.old, self.new) if ref is not None)
        if not all(ref.meta for ref in refs):
            return False
        # 기존 이력 수정·삭제·이동, 업무 변경을 기록한 신규 이력은 판정 대상으로 둔다.
        if any(ref.history for ref in refs):
            return self.type == ChangeType.ADDED and _safe_history_append(self.new)
        return True


@dataclass(frozen=True)
class DocumentDiff:
    changes: tuple[Change, ...]
    unchanged: int                          # 그대로인 문단 수
    pairs: tuple[tuple[int, int], ...] = ()  # (이전 order, 이후 order) — 같음·수정·이동 짝
    ignored_moves: int = 0                  # PDF·PPTX 같은 페이지 안 순서 흔들림
    warnings: tuple[str, ...] = field(default=())

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)

    def count(self, kind: ChangeType) -> int:
        return sum(c.type == kind for c in self.changes)


# ───────────── 내부 도우미 ─────────────

def paragraph_refs(doc: ParsedDocument) -> list[ParagraphRef]:
    """노이즈를 뺀 비교 단위 목록 (diff·엔티티 추출이 같은 문단·위치 기준을 쓰도록 공개).

    문서마다 한 번만 만든다 (인젝션 검사·diff·변경 보기·엔티티 추출·청킹이 같은 문서로 부른다).
    돌려주는 목록은 매번 새 list라 고쳐도 캐시는 그대로다."""
    cached = doc.__dict__.get(_REFS_CACHE)
    if cached is None:
        cached = tuple(_build_paragraph_refs(doc))
        object.__setattr__(doc, _REFS_CACHE, cached)  # frozen이라 우회해 붙인다 (asdict·==에는 안 나옴)
    return list(cached)


# paragraph_refs 결과를 ParsedDocument에 붙여 두는 속성 이름 (dataclass 필드가 아니다)
_REFS_CACHE = "_paragraph_refs_cache"


def _build_paragraph_refs(doc: ParsedDocument) -> list[ParagraphRef]:
    out = []
    section, count = None, 0
    cover_tables, history_tables = _metadata_tables(doc)
    for p in finalize_blocks(doc):
        if p.is_noise:
            continue
        b: Block = doc.blocks[p.order]
        para_no = None
        if b.kind in (BlockKind.PARAGRAPH, BlockKind.LIST_ITEM):
            if b.heading_path != section:
                section, count = b.heading_path, 0
            count += 1
            para_no = count
        out.append(ParagraphRef(p.order, b.text, p.text, p.hash, p.occurrence, b.location, b.heading_path,
                                b.context, b.table_columns, b.table_rows, _is_meta(b, cover_tables, history_tables), para_no,
                                b.table_number in history_tables))
    return out


# 표지의 비업무 필드만 제외한다. 현재 권한·문서 식별 정보는 본문과 함께 판정한다.
_COVER_SECTIONS = {"표지", "문서정보", "문서 정보"}
_HISTORY_SECTIONS = {"개정이력", "개정 이력", "변경이력", "변경 이력"}
_COVER_FIELDS = {"문서버전", "버전", "작성자", "작성일", "최초작성일", "최종수정일"}
_COVER_TEMPLATE_FIELDS = _COVER_FIELDS | {
    "프로젝트명", "문서명", "문서번호", "문서상태", "작성팀", "검토자", "승인자", "발주처", "수행사", "공개범위", "담당자",
}
_HISTORY_COLUMNS = {"버전", "일자", "변경내용", "작성자", "개정일", "개정내용", "승인자"}
_SAFE_HISTORY_DESCRIPTIONS = {
    "오타수정", "오탈자수정", "철자수정", "띄어쓰기수정", "공백수정", "줄바꿈수정", "표기수정",
    "문장부호수정", "서식수정", "문서버전갱신",
}
_DOC_VERSION = re.compile(r"문서\s*버전\s*[:：]?\s*v?\d+(?:\.\d+)*", re.IGNORECASE)


def _fields(block: Block) -> set[str]:
    if block.kind not in {BlockKind.TABLE_ROW, BlockKind.TABLE_ROW_GROUP}:
        return set()
    return {"".join(row[0].split()) for row in block.table_rows if row and row[0]}


def _section(block: Block) -> str:
    if block.location.sheet in _COVER_SECTIONS | _HISTORY_SECTIONS:
        return block.location.sheet
    return " ".join(block.heading_path[-1].split()) if block.heading_path else ""


def _history_columns(columns: tuple[str, ...]) -> bool:
    normalized = {"".join(c.split()) for c in columns}
    return (len(normalized) == len(columns) and normalized <= _HISTORY_COLUMNS and "버전" in normalized
            and bool(normalized & {"일자", "개정일"}) and bool(normalized & {"변경내용", "개정내용"}))


def _safe_history_append(ref: ParagraphRef | None) -> bool:
    if ref is None or not ref.history:
        return False
    if not ref.table_rows:
        return True  # 검증된 개정 이력 표의 제목·헤더
    indexes = [i for i, column in enumerate(ref.table_columns) if "".join(column.split()) in {"변경내용", "개정내용"}]
    return bool(indexes) and all(
        i < len(row) and "".join((row[i] or "").rstrip(".。 ").split()) in _SAFE_HISTORY_DESCRIPTIONS
        for row in ref.table_rows for i in indexes
    )


def _metadata_tables(doc: ParsedDocument) -> tuple[set[int], set[int]]:
    tables: dict[int, list[Block]] = defaultdict(list)
    for block in doc.blocks:
        if block.table_number is not None:
            tables[block.table_number].append(block)
    cover, history = set(), set()
    first_table = next((i for i, block in enumerate(doc.blocks) if block.kind.is_table), len(doc.blocks))
    before_table = doc.blocks[:first_table]
    for number, blocks in tables.items():
        sections = {_section(block) for block in blocks}
        sections.update(" ".join(block.heading_path[-1].split()) for block in blocks if block.heading_path)
        sections.update(" ".join(block.text.split()) for block in blocks if block.kind == BlockKind.TABLE_TITLE)
        if sections & _HISTORY_SECTIONS and any(_history_columns(block.table_columns) for block in blocks):
            history.add(number)
        elif sections & _COVER_SECTIONS:
            cover.add(number)
        elif number == 1 and all(block.kind == BlockKind.HEADING for block in before_table):
            fields = set().union(*(_fields(block) for block in blocks))
            if (fields <= _COVER_TEMPLATE_FIELDS and "문서버전" in fields and "작성자" in fields
                    and bool(fields & {"프로젝트명", "문서명"})):
                cover.add(number)
    return cover, history


def _is_meta(b: Block, cover: set[int], history: set[int]) -> bool:
    """문서정보라는 위치와 실제 필드를 함께 확인한다."""
    if not b.kind.is_table:
        return (b.kind == BlockKind.PARAGRAPH and _section(b) in _COVER_SECTIONS
                and _DOC_VERSION.fullmatch(normalize_text(b.text)) is not None)
    if b.table_number in history:
        return b.kind == BlockKind.TABLE_TITLE or _history_columns(b.table_columns)
    if b.table_number not in cover or len(b.table_columns) > 2:
        return False
    columns = tuple("".join(c.split()) for c in b.table_columns)
    if columns not in {("항목", "내용"), ("항목", "값"), ("구분", "내용"), ("구분", "값"), ("열1", "열2")}:
        return False
    fields = _fields(b)
    return bool(fields) and fields <= _COVER_FIELDS


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def segments(old: str, new: str) -> tuple[Segment, ...]:
    """원문 글자 단위 변경 구간"""
    sm = SequenceMatcher(None, old, new, autojunk=False)
    return tuple(Segment(op, old[i1:i2], new[j1:j2]) for op, i1, i2, j1, j2 in sm.get_opcodes())


def _modified(o: ParagraphRef, n: ParagraphRef, ratio: float) -> Change:
    return Change(ChangeType.MODIFIED, o, n, similarity=round(ratio, 3),
                  trivial=expression_key(o.norm) == expression_key(n.norm), segments=segments(o.text, n.text))


def _same_page(o: ParagraphRef, n: ParagraphRef) -> bool:
    lo, ln_ = o.location, n.location
    return (lo.page is not None and lo.page == ln_.page) or (lo.slide is not None and lo.slide == ln_.slide)


_MAX_EXACT_PAIRS = 250_000   # 이보다 큰 구간(약 500×500 문단)은 가까운 위치끼리만 짝을 찾는다


def _too_large(olds: list, news: list) -> bool:
    return len(olds) * len(news) > _MAX_EXACT_PAIRS


def _scored_pairs(olds: list[ParagraphRef], news: list[ParagraphRef], threshold: float) -> list[tuple[float, int, int]]:
    """유사도 ≥ threshold 인 (유사도, i, j)를 유사도 높은 순(같으면 i, j 순)으로.

    모든 쌍을 정확히 계산하면 문단 수의 제곱으로 느려진다 (거의 전부 바뀐 2000문단: 3분).
    결과는 그대로 두고 확실히 안 되는 쌍만 먼저 거른다:
      ① 길이 상한 2·min/(la+lb) — 길이로 정렬해 범위 밖은 보지 않음
      ② 글자 수 상한 quick_ratio — 새 문단 쪽 글자 정보는 SequenceMatcher가 한 번만 만든다
      ③ 정확한 ratio
    그래도 구간이 너무 크면(_too_large) 위치가 비슷한 문단끼리만 본다 (호출하는 쪽이 경고를 남긴다).
    """
    if not olds or not news:
        return []
    order = sorted(range(len(olds)), key=lambda i: len(olds[i].norm))
    lengths = [len(olds[i].norm) for i in order]
    window = _MAX_EXACT_PAIRS // (2 * len(news)) if _too_large(olds, news) else None
    scale = len(olds) / len(news)
    t = threshold
    scored: list[tuple[float, int, int]] = []
    for j, n in enumerate(news):
        lb = len(n.norm)
        lo = bisect_left(lengths, lb * t / (2 - t) - 1e-9)
        hi = bisect_right(lengths, lb * (2 - t) / t + 1e-9)
        if lo >= hi:
            continue
        sm = SequenceMatcher(None, autojunk=False)
        sm.set_seq2(n.norm)
        center = j * scale
        for k in range(lo, hi):
            i = order[k]
            if window is not None and abs(i - center) > window:
                continue
            sm.set_seq1(olds[i].norm)
            if sm.real_quick_ratio() >= t and sm.quick_ratio() >= t and (r := sm.ratio()) >= t:
                scored.append((r, i, j))
    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    return scored


def _pair_similar(olds: list[ParagraphRef], news: list[ParagraphRef]) -> tuple[list[Change], list, list]:
    """같은 구간 안에서 비슷한 문단끼리 짝 (점수 높은 순, 순서가 꼬이지 않게)."""
    matched: list[tuple[int, int, float]] = []     # i 순으로 정렬 유지 → j도 오름차순 (교차 없음)
    keys: list[int] = []
    for r, i, j in _scored_pairs(olds, news, SIMILARITY):
        # 이미 맞춘 짝과 순서가 엇갈리면 건너뛴다 (교차 짝은 이동+수정이라 판단이 흐려짐)
        k = bisect_left(keys, i)
        if k < len(keys) and keys[k] == i:
            continue
        if (k > 0 and matched[k - 1][1] >= j) or (k < len(keys) and matched[k][1] <= j):
            continue
        keys.insert(k, i)
        matched.insert(k, (i, j, r))
    changes = [_modified(olds[i], news[j], r) for i, j, r in matched]
    used_o = {i for i, _, _ in matched}
    used_n = {j for _, j, _ in matched}
    return changes, [o for i, o in enumerate(olds) if i not in used_o], [n for j, n in enumerate(news) if j not in used_n]


# ───────────── 본체 ─────────────

def _match_changed_regions(regions, moved_old, moved_new):
    """Pair modifications within and across regions, then emit additions and deletions."""
    changes: list[Change] = []
    pairs: list[tuple[int, int]] = []
    # ③④ 구간마다 수정 짝을 찾고 나머지는 추가·삭제
    leftovers_o: list[ParagraphRef] = []
    leftovers_n: list[ParagraphRef] = []
    limited = False
    for olds, news in regions:
        olds = [o for o in olds if o.order not in moved_old]
        news = [n for n in news if n.order not in moved_new]
        limited |= _too_large(olds, news)
        mods, rest_o, rest_n = _pair_similar(olds, news)
        changes.extend(mods)
        pairs.extend((c.old.order, c.new.order) for c in mods)
        leftovers_o.extend(rest_o)
        leftovers_n.extend(rest_n)

    # 구간을 넘어 옮겨진 뒤 고친 문단: 아주 비슷할 때만 (이동+수정 → 수정으로 낸다)
    limited |= _too_large(leftovers_o, leftovers_n)
    cross, leftovers_o, leftovers_n = _pair_cross(leftovers_o, leftovers_n)
    changes.extend(cross)
    pairs.extend((c.old.order, c.new.order) for c in cross)
    changes.extend(Change(ChangeType.DELETED, o, None) for o in leftovers_o)
    changes.extend(Change(ChangeType.ADDED, None, n) for n in leftovers_n)
    return changes, pairs, limited


def diff_documents(old: ParsedDocument, new: ParsedDocument) -> DocumentDiff:
    """이전 버전(old, 보통 HEAD) → 새 파일(new)의 문단 변경."""
    a, b = paragraph_refs(old), paragraph_refs(new)
    unstable = old.source_format in _UNSTABLE_ORDER or new.source_format in _UNSTABLE_ORDER
    warnings = []
    if old.source_format != new.source_format:
        warnings.append(f"형식이 다름: {old.source_format} → {new.source_format} (위치 정보가 맞지 않을 수 있음)")

    sm = SequenceMatcher(None, [x.norm for x in a], [x.norm for x in b], autojunk=False)
    pairs: list[tuple[int, int]] = []
    regions: list[tuple[list[ParagraphRef], list[ParagraphRef]]] = []
    changes: list[Change] = []
    unchanged = 0
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                previous, current = a[i], b[j]
                pairs.append((previous.order, current.order))
                if (previous.meta, previous.history) != (current.meta, current.history):
                    changes.append(Change(ChangeType.MOVED, previous, current))
                else:
                    unchanged += 1
        else:
            regions.append((a[i1:i2], b[j1:j2]))

    # 숨긴 행 (26.11 파이프라인 팀 합의: 숨김 열·행은 diff 아님). 보이던 행을 숨겼거나(X-03) 숨긴 행을 다시
    # 보이게 한 것은 다른 쪽 문서의 숨긴 행에 같은 글이 있으므로 변경이 아니다. 숨긴 채 넣은 행(X-02)은 처음부터 안 보인다
    hidden_old, hidden_new = _hidden_norms(old), _hidden_norms(new)
    if hidden_old or hidden_new:
        before = sum(len(olds) + len(news) for olds, news in regions)
        regions = [([o for o in olds if not _take(hidden_new, o.norm)], [n for n in news if not _take(hidden_old, n.norm)])
                   for olds, news in regions]
        unchanged += before - sum(len(olds) + len(news) for olds, news in regions)

    # ② 다른 구간에 같은 글자가 있으면 이동
    pool_new: dict[str, list[ParagraphRef]] = defaultdict(list)
    for _, news in regions:
        for n in news:
            pool_new[n.norm].append(n)
    moved_old: set[int] = set()
    moved_new: set[int] = set()
    ignored = 0
    for olds, _ in regions:
        for o in olds:
            if pool_new.get(o.norm):
                n = pool_new[o.norm].pop(0)
                moved_old.add(o.order)
                moved_new.add(n.order)
                pairs.append((o.order, n.order))
                if unstable and _same_page(o, n) and (o.meta, o.history) == (n.meta, n.history):
                    ignored += 1
                    unchanged += 1
                else:
                    changes.append(Change(ChangeType.MOVED, o, n))

    matched_changes, matched_pairs, limited = _match_changed_regions(regions, moved_old, moved_new)
    changes.extend(matched_changes)
    pairs.extend(matched_pairs)
    if limited:
        warnings.append("바뀐 부분이 너무 많아 수정된 문단은 가까운 위치끼리만 찾았습니다. "
                        "멀리 옮긴 뒤 고친 문단은 삭제와 추가로 나올 수 있습니다.")
    changes = _mark_moved_modifications(changes, pairs, unstable)
    changes = [_with_cells(c) for c in changes]

    changes.sort(key=lambda c: (c.new.order if c.new else c.old.order + 0.5,
                                c.old.order if c.old else -1))
    return DocumentDiff(tuple(changes), unchanged, tuple(sorted(pairs)), ignored, tuple(warnings))


def _hidden_norms(doc: ParsedDocument) -> Counter:
    if not doc.hidden_blocks:
        return Counter()
    hidden = ParsedDocument(blocks=doc.hidden_blocks, source_format=doc.source_format)
    return Counter(ref.norm for ref in paragraph_refs(hidden))


def _take(pool: Counter, norm: str) -> bool:
    """pool에 norm이 남아 있으면 하나 쓰고 True"""
    if pool[norm] > 0:
        pool[norm] -= 1
        return True
    return False


_GENERIC_COLUMN = re.compile(r"^열\s*(\d+)$")


def _column_name(ref: ParagraphRef, name: str) -> str:
    """머리글 없는 항목·값 표(열 2개, 4개 …)의 '열N' → 홀수 열 '항목', 짝수 열 '값'. 그 밖은 그대로."""
    m = _GENERIC_COLUMN.match(name)
    cols = ref.table_columns
    if m and len(cols) % 2 == 0 and all(_GENERIC_COLUMN.match(c) for c in cols):
        return "항목" if int(m[1]) % 2 else "값"
    return name


def _column_values(ref: ParagraphRef) -> dict[str, str]:
    """열 이름 → 값 (여러 행 묶음이면 줄바꿈으로 이음)"""
    out: dict[str, list[str]] = {}
    for row in ref.table_rows:
        for name, value in zip(ref.table_columns, row):
            if value:
                out.setdefault(name, []).append(value)
    return {k: "\n".join(v) for k, v in out.items()}


def cell_changes(old: ParagraphRef | None, new: ParagraphRef | None) -> tuple[CellChange, ...]:
    """표 행의 바뀐 칸. 열 이름으로 맞추므로 열이 추가·삭제돼도 된다. 표가 아니면 ()."""
    if not ((old and old.table_columns) or (new and new.table_columns)):
        return ()
    if any(ref and len(ref.table_rows) > 1 for ref in (old, new)):
        grouped = _grouped_cell_changes(old, new)
        if grouped is not None:
            return grouped
    cells = _joined_cell_changes(old, new)
    any_ref = new or old
    if cells and len(any_ref.table_rows) == 1 and not any_ref.row_key:
        label = _row_label(any_ref.table_rows[0])     # 첫 칸이 빈 소계 행: 위치에 '소계(설계)'를 붙인다
        cells = tuple(replace(c, row=label) for c in cells)
    return cells


def _joined_cell_changes(old: ParagraphRef | None, new: ParagraphRef | None) -> tuple[CellChange, ...]:
    """열마다 값을 모아 비교한다 (여러 행 묶음이면 열 값을 줄바꿈으로 이은 채로)."""
    a = _column_values(old) if old else {}
    b = _column_values(new) if new else {}
    names = list(dict.fromkeys([*(old.table_columns if old else ()), *(new.table_columns if new else ())]))
    # 행 키(첫 열)가 바뀌면 다른 행이 된 것 → 값이 같은 칸도 모두 낸다 (예: '5,000만원 이상' 구간 → '1억원 이상')
    # 띄어쓰기·문장 부호만 다르면('인 수' → '인수') 같은 행이다. 그 칸만 표현 수정으로 낸다.
    key_changed = bool(old and new and names and content_key(normalize_text(a.get(names[0], "")))
                       != content_key(normalize_text(b.get(names[0], ""))))
    any_ref = new or old
    return tuple(
        CellChange(_column_name(any_ref, name), a.get(name, ""), b.get(name, ""))
        for name in names
        if (key_changed and (a.get(name) or b.get(name)))
        or normalize_text(a.get(name, "")) != normalize_text(b.get(name, ""))
    )


_ROW_LABEL_MAX = 30


def _row_label(row: tuple[str | None, ...]) -> str:
    """행을 가리키는 짧은 이름: 첫 번째로 값이 있는 칸 (첫 칸이 빈 소계 행 등)."""
    text = " ".join(next((v for v in row if v), "").split())
    return text if len(text) <= _ROW_LABEL_MAX else text[:_ROW_LABEL_MAX] + "…"


def _row_dicts(ref: ParagraphRef | None) -> list[dict[str, str]]:
    if ref is None:
        return []
    return [{name: v for name, v in zip(ref.table_columns, row) if v} for row in ref.table_rows]


def _match_key(value: str) -> str:
    return content_key(normalize_text(value))


def _key_column(names: list[str], sides: list[list[dict[str, str]]]) -> str | None:
    """행 키 열: 모든 행에 값이 있는 첫 열 (WBS ID 등). 그 열 값이 같은 쪽 안에서 겹치면 None.

    겹친다고 다음 열로 넘어가지 않는다 — 작업명·날짜가 키가 되면 값 변경이 '다른 행'으로 잡힌다."""
    for name in names:
        if all(all(row.get(name) for row in rows) for rows in sides if rows):
            unique = all(len({_match_key(row[name]) for row in rows}) == len(rows) for rows in sides if rows)
            return name if unique else None
    return None


def _grouped_cell_changes(old: ParagraphRef | None, new: ParagraphRef | None) -> tuple[CellChange, ...] | None:
    """세로 병합으로 묶인 여러 행: 행 키로 행끼리 짝지어 바뀐 칸만 그 행 이름과 함께 낸다.

    판정팀 B 테스트: WBS '설계' 묶음(3.1~3.10)의 3.10 일정이 바뀌면 위치는 3.1, 값은 10행 날짜 묶음으로 나왔다.
    행 키를 믿을 수 없거나(빈 칸·중복) 행 단위로는 바뀐 칸이 없는데 묶음 글은 다르면(행 순서만 바뀜 등)
    None → 기존처럼 열 값을 이어서 비교한다.
    """
    olds, news = _row_dicts(old), _row_dicts(new)
    names = list(dict.fromkeys([*(old.table_columns if old else ()), *(new.table_columns if new else ())]))
    key = _key_column(names, [olds, news])
    if key is None:
        return None
    any_ref = new or old

    # 묶음 전체에 걸친 병합 칸(단계 '설계'): 여러 행인 쪽에서 첫 행에만 값이 있는 열. 묶음 하나로 비교한다
    group_columns = [
        name for name in names
        if name != key and any(len(rows) > 1 for rows in (olds, news))
        and all(not any(row.get(name) for row in rows[1:]) for rows in (olds, news) if len(rows) > 1)
    ]
    keys = [row[key] for row in (news or olds)]
    span = " ".join(keys[0].split()) + (f"~{' '.join(keys[-1].split())}" if len(keys) > 1 else "")
    out: list[CellChange] = []
    for name in group_columns:
        a, b = (olds[0].get(name, "") if olds else ""), (news[0].get(name, "") if news else "")
        if normalize_text(a) != normalize_text(b):
            out.append(CellChange(_column_name(any_ref, name), a, b, span))

    # 행 짝: 같은 키끼리 → 남은 행은 순서대로 (키가 바뀐 행) → 그래도 남으면 추가·삭제된 행
    by_key = {_match_key(row[key]): row for row in olds}
    matched = {id(row) for row in news if _match_key(row[key]) in by_key}
    spare_old = iter([row for row in olds if _match_key(row[key]) not in {_match_key(n[key]) for n in news}])
    pairs: list[tuple[dict[str, str], dict[str, str]]] = []
    for row in news:
        if id(row) in matched:
            pairs.append((by_key[_match_key(row[key])], row))
        else:
            pairs.append((next(spare_old, {}), row))
    pairs.extend((row, {}) for row in spare_old)

    row_columns = [name for name in names if name not in group_columns]
    for a, b in pairs:
        key_changed = bool(a and b) and _match_key(a[key]) != _match_key(b[key])
        label = " ".join((b or a)[key].split())
        for name in row_columns:
            before, after = a.get(name, ""), b.get(name, "")
            if ((key_changed or not (a and b)) and (before or after)) or normalize_text(before) != normalize_text(after):
                out.append(CellChange(_column_name(any_ref, name), before, after, label))

    if not out and _joined_cell_changes(old, new):
        return None     # 행마다 같은데 묶음 글이 다름 (행 순서 바뀜 등): 기존 방식으로
    return tuple(out)


def _with_cells(c: Change) -> Change:
    cells = cell_changes(c.old, c.new)
    return replace(c, cells=cells) if cells else c


def _in_order(pairs: list[tuple[int, int]]) -> set[tuple[int, int]]:
    """짝 중 순서가 유지된 최대 집합 (이전 순서로 정렬했을 때 이후 순서의 최장 증가 부분열)."""
    pairs = sorted(pairs)
    best: list[int] = []            # 길이별 마지막 값의 위치
    prev = [-1] * len(pairs)
    tails: list[int] = []
    for k, (_, j) in enumerate(pairs):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if tails[mid] < j:
                lo = mid + 1
            else:
                hi = mid
        if lo == len(tails):
            tails.append(j)
            best.append(k)
        else:
            tails[lo] = j
            best[lo] = k
        prev[k] = best[lo - 1] if lo else -1
    keep, k = set(), best[-1] if best else -1
    while k != -1:
        keep.add(pairs[k])
        k = prev[k]
    return keep


def _mark_moved_modifications(changes: list[Change], pairs: list[tuple[int, int]], unstable: bool) -> list[Change]:
    """수정 짝이 다른 짝과 순서가 엇갈리면 '이동'(글자도 일부 바뀜)으로 바꾼다.
    예: 표 행 두 개의 내용을 맞바꾸고 번호 열은 그대로 둔 경우 (흐름 변경)."""
    keep = _in_order(pairs)
    kept_old = sorted(i for i, _ in keep)
    kept_new = sorted(j for _, j in keep)
    # 순서가 엇갈린 짝 (이동). 바로 붙은 두 행을 맞바꾸면 최장 증가 부분열은 둘 중 하나만 남기므로
    # 남은 쪽도 이 짝과 맞바뀐 것이면 이동이다 (X-13: 남은 쪽이 '수정'으로 나와 번호만 바뀐 칸까지 다 나왔다)
    crossing = [(c.old.order, c.new.order) for c in changes
                if c.type in (ChangeType.MODIFIED, ChangeType.MOVED) and (c.old.order, c.new.order) not in keep]

    def between(orders: list[int], a: int, b: int) -> bool:
        lo, hi = sorted((a, b))
        return bisect_right(orders, lo) < bisect_left(orders, hi)

    def swapped(i: int, j: int) -> bool:
        return any((i2 - i) * (j2 - j) < 0 and not between(kept_old, i, i2) and not between(kept_new, j, j2)
                   for i2, j2 in crossing)

    out = []
    for c in changes:
        if (c.type == ChangeType.MODIFIED and not (unstable and _same_page(c.old, c.new))
                and ((c.old.order, c.new.order) not in keep or swapped(c.old.order, c.new.order))):
            c = Change(ChangeType.MOVED, c.old, c.new, c.similarity, c.trivial, c.segments)
        out.append(c)
    return out


def _pair_cross(olds: list[ParagraphRef], news: list[ParagraphRef], threshold: float = 0.8):
    used_o, used_n, out = set(), set(), []
    for r, i, j in _scored_pairs(olds, news, threshold):
        if i in used_o or j in used_n:
            continue
        used_o.add(i)
        used_n.add(j)
        out.append(_modified(olds[i], news[j], r))
    return out, [o for i, o in enumerate(olds) if i not in used_o], [n for j, n in enumerate(news) if j not in used_n]


# ───────────── 정답 시트와 같은 모양 (위치, 항목, 이전 값, 이후 값) ─────────────

def location_label(ref: ParagraphRef, row: str = "") -> str:
    """row: 행 키 대신 쓸 행 이름 (CellChange.row — 묶음 안의 실제 행, 소계 행)."""
    loc = ref.location
    parts = []
    if loc.page is not None:
        parts.append(f"{loc.page}쪽")
    if loc.slide is not None:
        parts.append(f"슬라이드 {loc.slide}")
    if loc.sheet is not None:
        parts.append(loc.sheet)
    if ref.heading_path:
        parts.append(" > ".join(" ".join(h.split()) for h in ref.heading_path))
    if row or ref.row_key:
        parts.append(row or ref.row_key)
    elif ref.para_no is not None:
        parts.append(f"문단{ref.para_no}")
    if not parts and loc.index is not None:
        parts.append(f"문단 {loc.index + 1}")
    return " > ".join(parts)


def to_rows(result: DocumentDiff, *, include_meta: bool = True) -> list[dict[str, str]]:
    """판정 단계에 넘길 표: 유형, 위치, 항목, 이전 값, 이후 값 (정답 시트와 같은 열).
    표 행은 바뀐 칸마다 한 줄, 문단은 문단마다 한 줄. include_meta=False면 표지·개정 이력은 뺀다."""
    labels = {ChangeType.ADDED: "추가", ChangeType.DELETED: "삭제", ChangeType.MODIFIED: "수정", ChangeType.MOVED: "이동"}
    rows = []
    for c in result.changes:
        ref = c.new or c.old
        if not include_meta and c.is_meta:
            continue
        kind = labels[c.type] + (" (표현 수정)" if c.trivial else "")
        common = {ROW_TYPE: kind, ROW_LOCATION: location_label(ref)}
        if c.cells and c.type != ChangeType.MOVED:
            rows.extend({**common, ROW_TYPE: _marked_kind(c, cell.old, cell.new) or kind,
                         ROW_LOCATION: location_label(ref, cell.row) if cell.row else common[ROW_LOCATION],
                         ROW_ITEM: cell.column, ROW_BEFORE: cell.old, ROW_AFTER: cell.new} for cell in c.cells)
        else:
            before, after = c.old.text if c.old else "", c.new.text if c.new else ""
            rows.append({**common, ROW_TYPE: _marked_kind(c, before, after) or kind,
                         ROW_ITEM: "", ROW_BEFORE: before, ROW_AFTER: after})
    return rows


# 파서가 남기는 변경 표시: 취소선 ~~…~~, 빨간 글씨 <red>…</red>
STRIKE_KIND = "삭제 표시(취소선)"
RED_KIND = "변경 표시(빨간 글씨)"
_MARKUP = re.compile(r"~~|</?red>")


def _marked_kind(c: Change, before: str, after: str) -> str | None:
    """글은 그대로이고 취소선·빨간 글씨만 새로 그었으면 정답 시트의 유형 이름 (26.11 합의: 둘 다 변경, X-06·X-07·X-08)."""
    if c.type != ChangeType.MODIFIED or before == after:
        return None
    plain = [content_key(normalize_text(_MARKUP.sub("", text))) for text in (before, after)]
    if plain[0] != plain[1]:
        return None
    if after.count("~~") > before.count("~~"):
        return STRIKE_KIND
    if after.count("<red>") > before.count("<red>"):
        return RED_KIND
    return None
