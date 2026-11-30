"""
* HEAD 덮어쓰기 검사 (APV-06): 기준 버전 · 현재 HEAD · 내 파일 3자 비교

제출자가 받아서 고친 기준 버전(base) 이후 다른 사람이 HEAD에 반영한 변경이
내 파일(mine)에 없으면, 내 파일을 반영할 때 그 변경이 사라진다 → 사라질 문단 목록을 돌려준다.

- 기준 → HEAD 변경마다, 내 파일이 그 변경을 담고 있는지 본다 (텍스트 문단만, 파일은 합치지 않음)
- 기준 → 내 파일에서 일부러 지운 문단은 경고하지 않는다
- 같은 문단을 HEAD와 내 파일이 서로 다르게 고쳤으면 '충돌'로 알린다 (어느 쪽이든 하나는 사라짐)
- 이동만 한 변경은 내용이 사라지지 않으므로 경고하지 않는다
- 표지·개정 이력(문서 버전·승인자 등, ParagraphRef.meta)은 제출할 때마다 바뀌므로 경고하지 않는다
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import Enum

from app.pipeline.diff.diff import (
    Change,
    ChangeType,
    DocumentDiff,
    ParagraphRef,
    diff_documents,
)
from app.pipeline.models import ParsedDocument


class LossKind(str, Enum):
    ADDITION_LOST = "addition_lost"         # HEAD에 추가된 문단이 내 파일에 없음
    EDIT_LOST = "edit_lost"                 # HEAD에서 고친 문단이 내 파일엔 예전 그대로
    DELETION_LOST = "deletion_lost"         # HEAD에서 지운 문단이 내 파일에 다시 살아남
    CONFLICT = "conflict"                   # 같은 문단을 HEAD와 내 파일이 서로 다르게 고침


@dataclass(frozen=True)
class Loss:
    kind: LossKind
    head_change: Change                     # 기준 → HEAD 변경 (이게 사라짐)
    mine: ParagraphRef | None = None        # 충돌일 때 내 파일 쪽 문단

    @property
    def head_text(self) -> str:
        """사라질 HEAD 문단 글자 (삭제가 사라지는 경우는 HEAD에서 지운 글자)"""
        c = self.head_change
        return (c.new or c.old).text


@dataclass(frozen=True)
class OverwriteCheck:
    losses: tuple[Loss, ...]
    base_to_head: DocumentDiff
    base_to_mine: DocumentDiff

    @property
    def has_losses(self) -> bool:
        return bool(self.losses)

    def message(self, head_version: str) -> str:
        """예: '이 파일을 반영하면 v5의 변경 3곳이 사라집니다'"""
        if not self.losses:
            return ""
        return f"이 파일을 반영하면 {head_version}의 변경 {len(self.losses)}곳이 사라집니다"


def check_overwrite(base: ParsedDocument, head: ParsedDocument, mine: ParsedDocument) -> OverwriteCheck:
    to_head = diff_documents(base, head)
    to_mine = diff_documents(base, mine)

    # 기준 문단(order)이 내 파일에서 어떻게 됐는지: 그대로 / 고침 / 지움
    mine_changed: dict[int, Change] = {}
    for c in to_mine.changes:
        if c.old is not None:
            mine_changed[c.old.order] = c
    # 기준에 없던 글자는 기준 → 내 파일 diff의 추가·수정 쪽에 반드시 나온다
    mine_norms = Counter(c.new.norm for c in to_mine.changes if c.new is not None)

    losses: list[Loss] = []
    for hc in to_head.changes:
        if (hc.old and hc.old.meta) or (hc.new and hc.new.meta):
            continue  # 문서 버전·승인자 같은 메타는 매 제출마다 다르다
        if hc.type == ChangeType.MOVED and hc.old.norm == hc.new.norm:
            continue  # 순서만 바뀜 → 내용은 안 사라짐
        if hc.type == ChangeType.ADDED:
            if not _take(mine_norms, hc.new.norm):
                losses.append(Loss(LossKind.ADDITION_LOST, hc))
            continue

        base_order = hc.old.order
        mc = mine_changed.get(base_order)
        if hc.type == ChangeType.DELETED:
            if mc is None:                              # 내 파일엔 기준 문단이 그대로 있음
                losses.append(Loss(LossKind.DELETION_LOST, hc))
            elif mc.type in (ChangeType.MODIFIED, ChangeType.MOVED) and mc.new.norm != hc.old.norm:
                losses.append(Loss(LossKind.CONFLICT, hc, mc.new))
            continue                                    # 나도 지웠으면 같은 결과

        # HEAD가 고친 문단 (수정, 이동+수정)
        if _take(mine_norms, hc.new.norm):
            continue                                    # 내 파일에 HEAD 글자가 있음 (이미 반영)
        if mc is None:
            losses.append(Loss(LossKind.EDIT_LOST, hc))
        elif mc.type == ChangeType.DELETED:
            continue                                    # 내가 일부러 지움 → 경고 안 함
        elif _keeps_head_edit(mc.new.norm, hc.old.norm, hc.new.norm):
            continue                                    # HEAD 글자를 받아 그 위에 더 고친 것
        else:
            losses.append(Loss(LossKind.CONFLICT, hc, mc.new))
    return OverwriteCheck(tuple(losses), to_head, to_mine)


def _take(counter: Counter, key: str) -> bool:
    if counter[key] > 0:
        counter[key] -= 1
        return True
    return False


_CONTEXT = 3   # HEAD가 바꾼 조각 앞뒤로 같이 확인할 글자 수


def _keeps_head_edit(mine: str, base: str, head: str) -> bool:
    """기준 → HEAD에서 바뀐 조각마다, 그 조각(앞뒤 몇 글자 포함)이 내 문단에 그대로 있으면
    HEAD 변경을 받아 그 위에서 고친 것으로 본다.

    유사도만 비교하면 같은 자리를 다른 값으로 고친 경우(HEAD 30일 · 내 파일 60일)를
    'HEAD에 더 가깝다'고 보고 놓친다. HEAD가 지운 곳은 지운 자리 앞뒤가 이어진 글자로 확인한다.
    HEAD 변경 바로 옆(앞뒤 몇 글자 안)을 내가 또 고쳤으면 충돌로 본다 (놓치는 것보다 안전).
    """
    sm = SequenceMatcher(None, base, head, autojunk=False)
    for op, _, _, j1, j2 in sm.get_opcodes():
        if op != "equal" and head[max(0, j1 - _CONTEXT):j2 + _CONTEXT] not in mine:
            return False
    return True
