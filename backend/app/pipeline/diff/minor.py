"""
* 경미한 변경 규칙 (개편안 3장 "경미한 변경 규칙"): 승인·영향 팀 알림 없이 바로 HEAD에 반영할 제출인지.

AI를 쓰지 않고 규칙으로만 판단한다. 잘못 판단하면 검토 없이 반영되므로 애매하면 '경미 아님'이다.
목표: 경미하지 않은 변경을 경미로 분류한 건수 0 (반대 방향 실수는 승인 한 번으로 끝난다).

판단은 행 단위가 아니라 제출 단위다. 표지·개정 이력(meta)을 뺀 본문을 순서대로 비교한다.
- 공백·줄바꿈·문장 부호만 바뀜 → 경미 (문단을 나누거나 합친 것도 줄바꿈이다)
- 한글 받침 오타(같은 음절에서 헷갈리는 받침 하나만, 단어당 2자까지: 안/않, 햇/했) → 경미
- 모음이 바뀐 오타는 경미 아님: '결재→결제', '개시→게시'처럼 모음 하나로 뜻이 바뀌는 단어가 많고 규칙으로 가릴 수 없다
- 숫자·날짜·금액·ID, 영문, 기호(○×≤≥%…), 문단 순서, 추가·삭제가 하나라도 바뀜 → 경미 아님
- 새 문서(v1), 덮어쓰기(기준 버전 ≠ HEAD), 바뀐 내용 없음 → 경미 아님
- 표지·개정 이력만 바뀜 → 경미 (오타만 고쳐도 개정 이력 행을 하나 더 쓰는 게 보통이다)

개인정보는 따로 막지 않는다: HEAD와 새 파일을 같은 키로 마스킹하므로 개인정보가 바뀌면 토큰이 달라져 경미 아님이 된다.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher

from app.pipeline.diff.diff import DocumentDiff, ParagraphRef, paragraph_refs
from app.pipeline.diff.three_way import OverwriteCheck
from app.pipeline.models import ParsedDocument
from app.pipeline.normalizing.normalize import expression_key, normalize_text

MAX_TYPO_RUN = 2        # 붙어 있는 오타 음절 수 상한 ('단어 안에서 철자 1~2자')

_CELL = "\x01"          # 표 칸 경계: 값이 옆 칸으로 옮겨 가면 다른 내용이다
_ROW = "\x02"
_HEADER = "\x03"

# 한글 음절 = 초성(19) × 중성(21) × 종성(28). 오타로 보는 건 초성·모음이 같고 받침만 아래 짝으로 다를 때다.
# 편집 거리로 보지 않는 이유: 한국어는 2음절 단어가 많아 '이상→이하', '있음→없음', '가능→불가능',
# '매월→매일', '가산→감산', '기결→미결'처럼 1~2자로 뜻이 뒤집힌다.
# 모음 혼동(ㅐ/ㅔ 등)도 넣지 않는다: '결재(승인)→결제(지불)', '개시(시작)→게시(올림)'처럼 뜻이 바뀐다.
_FINAL_GROUPS = ({4, 6}, {8, 15}, {19, 20})           # ㄴ/ㄶ, ㄹ/ㅀ, ㅅ/ㅆ (안/않, 햇/했)


@dataclass(frozen=True)
class MinorCheck:
    is_minor: bool
    reason: str             # 화면·감사 로그용 한 줄
    typos: int = 0          # 오타로 본 음절 수

    def as_dict(self) -> dict:
        return {"is_minor": self.is_minor, "reason": self.reason, "typos": self.typos}


NEW_DOCUMENT = MinorCheck(False, "새 문서는 경미한 변경으로 보지 않습니다.")
OVERWRITE = MinorCheck(False, "기준 버전이 현재 HEAD와 달라 경미한 변경으로 보지 않습니다.")
NO_CHANGES = MinorCheck(False, "바뀐 내용이 없어 일반 절차로 진행합니다.")
NOT_MINOR = MinorCheck(False, "내용이 바뀌어 일반 절차로 진행합니다.")
META_ONLY = MinorCheck(True, "표지·개정 이력만 바뀌었습니다.")
EXPRESSION_ONLY = MinorCheck(True, "공백·줄바꿈·문장 부호만 바뀌었습니다.")


def classify_minor(
    head: ParsedDocument | None,
    mine: ParsedDocument,
    diff: DocumentDiff | None,
    overwrite: OverwriteCheck | None = None,
) -> MinorCheck:
    """제출 전체가 경미한 변경인지. head·diff가 없으면 새 문서다."""
    if head is None or diff is None:
        return NEW_DOCUMENT
    if overwrite is not None:       # 기준 버전이 HEAD와 다를 때만 만들어진다 (잃는 내용이 없어도)
        return OVERWRITE
    if not diff.has_changes:
        return NO_CHANGES
    old, new = _keys(head), _keys(mine)
    typos = 0
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        # 줄바꿈: 문단을 나누거나 합치면 문단 목록은 달라도 이어 붙인 글자는 같다
        found = _typos("".join(old[i1:i2]), "".join(new[j1:j2]))
        if found is None:
            return NOT_MINOR
        typos += found
    if typos:
        return MinorCheck(True, f"철자 {typos}자와 공백·문장 부호만 바뀌었습니다.", typos)
    content_changed = any(not (c.new or c.old).meta for c in diff.changes)
    return EXPRESSION_ONLY if content_changed else META_ONLY


def _keys(doc: ParsedDocument) -> list[str]:
    """표지·개정 이력을 뺀 본문 문단의 비교 키 (순서대로). 표는 칸 경계를 남긴다."""
    return [_ref_key(ref) for ref in paragraph_refs(doc) if not ref.meta]


def _ref_key(ref: ParagraphRef) -> str:
    if not ref.table_rows:
        return expression_key(ref.norm)
    header = _HEADER + _CELL.join(expression_key(normalize_text(c)) for c in ref.table_columns)
    rows = (
        _CELL.join(expression_key(normalize_text(cell or "")) for cell in row) + _ROW
        for row in ref.table_rows
    )
    return header + "".join(rows)


def _typos(old: str, new: str) -> int | None:
    """old → new가 허용된 오타뿐이면 오타 음절 수, 아니면 None."""
    if old == new:
        return 0
    count = 0
    for op, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op != "replace" or i2 - i1 != j2 - j1 or i2 - i1 > MAX_TYPO_RUN:
            return None     # 글자 추가·삭제, 길이가 다른 바꿈, 3자 넘게 이어진 바꿈
        if not all(is_typo_pair(a, b) for a, b in zip(old[i1:i2], new[j1:j2], strict=True)):
            return None
        count += i2 - i1
    return count


def _syllable(ch: str) -> tuple[int, int, int] | None:
    code = ord(ch) - 0xAC00
    if not 0 <= code < 11172:
        return None
    return code // 588, (code % 588) // 28, code % 28


def _same_group(a: int, b: int, groups: tuple[set[int], ...]) -> bool:
    return any(a in g and b in g for g in groups)


def is_typo_pair(a: str, b: str) -> bool:
    """한글 음절 a → b가 흔한 받침 오타인지: 초성·모음이 같고 받침만 헷갈리는 짝으로 바뀜.

    영문·숫자·기호는 오타로 보지 않는다 ('max→min', 'GET→PUT', 'getUser→getUsers'는 다른 값이다).
    """
    sa, sb = _syllable(a), _syllable(b)
    if sa is None or sb is None or sa == sb or sa[:2] != sb[:2]:
        return False
    return _same_group(sa[2], sb[2], _FINAL_GROUPS)
