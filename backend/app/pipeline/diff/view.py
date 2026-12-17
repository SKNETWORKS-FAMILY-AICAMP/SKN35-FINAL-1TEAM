"""
* 변경 보기 묶음 (CHG-06): 바뀐 문단 + 앞뒤 문맥 문단

- 문서 전체가 아니라 바뀐 곳만 보여 준다 (전체는 원본 다운로드로). 대신 앞뒤 context개(기본 1)의
  그대로인 문단을 문맥으로 붙인다 → "이 경우", "위 기준"처럼 앞 문단을 가리키는 문장도 읽힌다 (팀 결정 2026-12-04)
- 새 문서 순서로 늘어놓고, 삭제된 문단은 이전 문서에서 바로 앞에 있던 짝 문단 뒤 자리에 끼운다
- 문맥이 겹치거나 맞닿은 묶음은 합치고, 묶음 사이에 생략한 그대로인 문단 수(skipped)를 준다
- 표지·개정 이력(meta) 변경은 묶음에 넣지 않고 meta 목록에 따로 담는다 (문맥 없이 바뀐 것만).
  화면은 '문서 정보'로 본문 변경과 나눠 보여 주고, 변경 목록(to_rows include_meta=False)·판정·요약에는 계속 빠진다
- 글은 analyze()가 넘긴 마스킹본 그대로. 변경자·버전은 백엔드가 채운다 (그 버전 제출자)
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import asdict, dataclass

from app.pipeline.diff.diff import (
    CellChange,
    Change,
    ChangeType,
    DocumentDiff,
    ParagraphRef,
    Segment,
    location_label,
    paragraph_refs,
    segments,
)
from app.pipeline.models import ParsedDocument
from app.safety.pii.patterns import MASK_TOKEN

CONTEXT = 1                 # 바뀐 문단 앞뒤로 붙이는 그대로인 문단 수

_TYPE = {
    ChangeType.ADDED: "added",
    ChangeType.DELETED: "removed",
    ChangeType.MODIFIED: "modified",
    ChangeType.MOVED: "moved",
}


@dataclass(frozen=True)
class ViewParagraph:
    id: str                         # "n12" 새 문서 12번 블록 · "o7" 삭제된 이전 문서 7번 블록 (같은 비교 안에서 고유)
    type: str                       # unchanged(문맥) · added · removed · modified · moved
    before: str | None              # 이전 글 (추가·문맥이면 None)
    after: str | None               # 이후 글 (삭제면 None)
    location: str                   # 화면용 위치 (변경 목록 '위치'와 같은 형식)
    moved_from: str | None = None   # 이동이면 이전 위치
    trivial: bool = False           # 문장 부호·띄어쓰기만 다름 (표현 수정)
    segments: tuple[Segment, ...] = ()      # 문단 안 바뀐 구간 (수정·이동+수정)
    cells: tuple[CellChange, ...] = ()      # 표 행이면 바뀐 칸


@dataclass(frozen=True)
class ViewHunk:
    skipped: int                    # 이 묶음 앞에서 생략한 그대로인 문단 수
    paragraphs: tuple[ViewParagraph, ...]


@dataclass(frozen=True)
class ChangeView:
    hunks: tuple[ViewHunk, ...]
    skipped_after: int              # 마지막 묶음 뒤에 생략한 그대로인 문단 수
    meta: tuple[ViewParagraph, ...] = ()    # 표지·개정 이력 변경 (문서 정보). 문맥 없이 바뀐 것만, 문서 위치 순

    def as_dict(self) -> dict:
        return {"hunks": [asdict(h) for h in self.hunks], "skipped_after": self.skipped_after,
                "meta": [asdict(p) for p in self.meta]}


def change_view(old: ParsedDocument, new: ParsedDocument, diff: DocumentDiff, context: int = CONTEXT) -> ChangeView:
    """diff(old → new)를 화면용 묶음으로. old·new는 diff에 쓴 문서 그대로(마스킹본)."""
    changes = [c for c in diff.changes if not (c.new or c.old).meta]
    # 문서 정보: diff는 유형별 순서라 문서 위치 순으로 (삭제는 이전 문서 위치 · 표지·개정 이력 몇 줄이라 근사로 충분)
    meta = tuple(_changed(c) for c in sorted((c for c in diff.changes if (c.new or c.old).meta),
                                              key=lambda c: (c.new or c.old).order))
    by_new = {c.new.order: c for c in changes if c.new is not None}
    deleted = sorted((c.old for c in changes if c.type == ChangeType.DELETED), key=lambda r: r.order)

    # 삭제 문단 자리: 이전 문서에서 바로 앞에 있던 짝(이동 제외) 문단의 새 위치 뒤
    moved = {(c.old.order, c.new.order) for c in changes if c.type == ChangeType.MOVED}
    anchors = sorted(p for p in diff.pairs if p not in moved)
    anchor_old = [o for o, _ in anchors]
    after_new: dict[int | None, list[ParagraphRef]] = {}
    for ref in deleted:
        k = bisect_left(anchor_old, ref.order)
        after_new.setdefault(anchors[k - 1][1] if k else None, []).append(ref)

    seq: list[ViewParagraph] = [_removed(r) for r in after_new.get(None, [])]
    for ref in paragraph_refs(new):
        # 표지·개정 이력은 본문 문맥으로 쓰지 않는다 (바뀌었으면 meta에만). 그 뒤에 올 삭제 문단은 그대로 끼운다
        if not ref.meta:
            c = by_new.get(ref.order)
            seq.append(_changed(c) if c else
                       ViewParagraph(f"n{ref.order}", "unchanged", None, ref.text, location_label(ref)))
        seq.extend(_removed(r) for r in after_new.get(ref.order, []))

    shown = sorted({
        j
        for i, p in enumerate(seq) if p.type != "unchanged"
        for j in range(max(0, i - context), min(len(seq), i + context + 1))
    })
    hunks: list[ViewHunk] = []
    start, prev = 0, -1
    for k, i in enumerate(shown):
        if k + 1 == len(shown) or shown[k + 1] != i + 1:      # 묶음 끝
            first = shown[start]
            hunks.append(ViewHunk(first - prev - 1, tuple(seq[first:i + 1])))
            start, prev = k + 1, i
    return ChangeView(tuple(hunks), len(seq) - prev - 1, meta)


def _changed(c: Change) -> ViewParagraph:
    """바뀐 문단 하나 (묶음·문서 정보가 같은 모양을 쓴다). 삭제는 이전 문서 블록, 나머지는 새 문서 블록 기준"""
    if c.new is None:
        return _removed(c.old)
    return ViewParagraph(
        f"n{c.new.order}", _TYPE[c.type],
        c.old.text if c.old else None, c.new.text, location_label(c.new),
        moved_from=location_label(c.old) if c.type == ChangeType.MOVED else None,
        trivial=c.trivial, segments=_segments(c.old.text, c.new.text) if c.segments else (), cells=c.cells,
    )


def _removed(ref: ParagraphRef) -> ViewParagraph:
    return ViewParagraph(f"o{ref.order}", "removed", ref.text, None, location_label(ref))


def _segments(old: str, new: str) -> tuple[Segment, ...]:
    """문단 안 바뀐 구간. 개인정보 토큰([PHONE_1a2b3c4d])은 한 글자처럼 다뤄 중간에서 쪼개지지 않게 한다
    (쪼개지면 화면이 '전화번호 가림' 칩으로 바꾸지 못하고 토큰 조각이 드러난다)."""
    tokens: dict[str, str] = {}

    def pack(text: str) -> str:
        return MASK_TOKEN.sub(lambda m: tokens.setdefault(m[0], chr(0xE000 + len(tokens))), text)

    packed = segments(pack(old), pack(new))
    if not tokens:
        return tidy_segments(packed)
    back = {v: k for k, v in tokens.items()}

    def unpack(text: str) -> str:
        return "".join(back.get(ch, ch) for ch in text)

    return tidy_segments(tuple(Segment(x.op, unpack(x.old), unpack(x.new)) for x in packed))


def tidy_segments(segs: tuple[Segment, ...]) -> tuple[Segment, ...]:
    """글자 단위 구간을 화면용으로: 바뀐 구간 사이의 한 글자 이하 '같음'은 바뀐 구간에 합친다
    (한국어는 '오만 원' → '칠만 원'처럼 조각이 잘게 나뉘어 강조가 얼룩덜룩해지므로)."""
    if not segs:
        return ()
    marked = [
        (s, s.op != "equal" or (0 < i < len(segs) - 1 and len(s.old.strip()) <= 1))
        for i, s in enumerate(segs)
    ]
    out: list[Segment] = []
    old = new = ""
    for s, changed in marked:
        if changed:
            old, new = old + s.old, new + s.new
            continue
        if old or new:
            out.append(_change(old, new))
            old = new = ""
        out.append(s)
    if old or new:
        out.append(_change(old, new))
    return tuple(out)


def _change(old: str, new: str) -> Segment:
    return Segment("insert" if not old else "delete" if not new else "replace", old, new)
