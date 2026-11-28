"""정규화·문단 diff(CHG-04)·3자 비교(APV-06) 테스트.
실행 (backend 폴더에서): uv run python -m pytest tests/unit/pipeline/test_diff.py"""

from pathlib import Path

import pytest

from app.pipeline.diff.diff import ChangeType, diff_documents, to_rows
from app.pipeline.diff.three_way import LossKind, check_overwrite
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument
from app.pipeline.normalizing.normalize import finalize_blocks, normalize_text


def doc(*texts: str, fmt: str = "docx", pages: list[int] | None = None) -> ParsedDocument:
    blocks = tuple(
        Block(BlockKind.PARAGRAPH, Location(index=i, page=pages[i] if pages else None), t, heading_path=("1. 개요",))
        for i, t in enumerate(texts)
    )
    return ParsedDocument(blocks=blocks, source_format=fmt)


# ───────────── 정규화 ─────────────

@pytest.mark.parametrize("a, b", [
    ("알림은 2일마다", "알림은  2일마다   "),          # 두 칸·끝 공백
    ("알림은 2일마다", "알림은 2일마다"),          # NBSP
    ("알림은 2일마다", "알림은\n2일마다"),              # 문단 안 줄바꿈
    ("70,000원", "７０，０００원"),                     # 전각
    ("\"승인\" 상태", "“승인” 상태"),         # 굽은 따옴표
    ("A-B", "A–B"),                                # en dash
    ("본문", "​본문﻿"),                       # 폭 없는 글자
])
def test_normalize_equal(a, b):
    assert normalize_text(a) == normalize_text(b)


def test_finalize_blocks_occurrence_and_noise():
    paras = finalize_blocks(doc("같은 문장", "- 3 -", "같은 문장", ""))
    assert [p.occurrence for p in paras] == [1, 1, 2, 1]
    assert [p.is_noise for p in paras] == [False, True, False, True]
    assert paras[0].hash == paras[2].hash
    assert [p.order for p in paras] == [0, 1, 2, 3]


# ───────────── diff ─────────────

def test_no_change_when_only_whitespace_differs():
    assert not diff_documents(doc("가 나", "다"), doc("가  나 ", "다")).has_changes


def test_added_deleted_modified():
    old = doc("첫 문단은 그대로다.", "발주 승인 한도는 500만 원이다.", "지울 문단이다.")
    new = doc("첫 문단은 그대로다.", "발주 승인 한도는 1,000만 원이다.", "완전히 새로 넣은 내용", )
    d = diff_documents(old, new)
    types = [c.type for c in d.changes]
    assert ChangeType.MODIFIED in types
    mod = next(c for c in d.changes if c.type == ChangeType.MODIFIED)
    assert "500" in mod.old.text and "1,000" in mod.new.text
    assert any(s.op != "equal" for s in mod.segments)
    assert d.count(ChangeType.ADDED) == 1 and d.count(ChangeType.DELETED) == 1
    assert d.unchanged == 1


def test_trivial_edit_flag():
    d = diff_documents(doc("검수는 3일 안에 한다"), doc("검수는 3일 안에 한다."))
    assert d.changes[0].type == ChangeType.MODIFIED and d.changes[0].trivial


def test_move_detected():
    d = diff_documents(doc("가 단계", "나 단계", "다 단계"), doc("나 단계", "가 단계", "다 단계"))
    assert [c.type for c in d.changes] == [ChangeType.MOVED]


def test_swap_with_fixed_number_column_is_move():
    old = doc("No: 1 | 단계: 상품준비중 변경 | 수행자: 관리자", "No: 2 | 단계: WMS 출고 지시 | 수행자: 시스템")
    new = doc("No: 1 | 단계: WMS 출고 지시 | 수행자: 시스템", "No: 2 | 단계: 상품준비중 변경 | 수행자: 관리자")
    d = diff_documents(old, new)
    assert ChangeType.MOVED in {c.type for c in d.changes}


def test_pdf_reorder_on_same_page_is_ignored():
    old = doc("가 문단", "나 문단", fmt="pdf", pages=[1, 1])
    new = doc("나 문단", "가 문단", fmt="pdf", pages=[1, 1])
    d = diff_documents(old, new)
    assert not d.has_changes and d.ignored_moves == 1


def test_duplicate_paragraphs_matched_in_order():
    d = diff_documents(doc("비고", "A", "비고", "B"), doc("비고", "A", "비고", "B", "비고"))
    assert [c.type for c in d.changes] == [ChangeType.ADDED]


def test_to_rows_shape():
    rows = to_rows(diff_documents(doc("한도 500"), doc("한도 900")))
    assert rows == [{"유형": "수정", "위치": "1. 개요 > 문단1", "항목": "", "이전 값": "한도 500", "이후 값": "한도 900"}]


# ───────────── 3자 비교 ─────────────

BASE = ("목적 문단이다.", "발주 한도는 500만 원이다.", "검수는 3일 안에 한다.", "지울 예정 문단이다.")


def test_mine_has_head_changes_no_warning():
    head = doc(BASE[0], "발주 한도는 1,000만 원이다.", BASE[2], "HEAD에서 새로 넣은 문단")
    mine = doc(BASE[0], "발주 한도는 1,000만 원이다.", "검수는 5일 안에 한다.", "HEAD에서 새로 넣은 문단")
    assert not check_overwrite(doc(*BASE), head, mine).has_losses


def test_head_changes_missing_from_mine():
    head = doc(BASE[0], "발주 한도는 1,000만 원이다.", BASE[2], "HEAD에서 새로 넣은 문단")  # 수정·삭제·추가
    mine = doc(BASE[0], BASE[1], "검수는 5일 안에 한다.", BASE[3])                          # 기준에서 검수만 고침
    check = check_overwrite(doc(*BASE), head, mine)
    assert [l.kind for l in check.losses] == [LossKind.EDIT_LOST, LossKind.ADDITION_LOST, LossKind.DELETION_LOST]
    assert check.message("v5") == "이 파일을 반영하면 v5의 변경 3곳이 사라집니다"


def test_deletion_lost_and_conflict():
    head = doc(BASE[0], "발주 한도는 1,000만 원이다.", BASE[2])            # 4번 삭제, 2번 수정
    mine = doc(BASE[0], "발주 한도는 700만 원이다.", BASE[2], BASE[3])     # 2번을 다르게 고침, 4번 그대로
    kinds = {l.kind for l in check_overwrite(doc(*BASE), head, mine).losses}
    assert kinds == {LossKind.CONFLICT, LossKind.DELETION_LOST}


def test_my_deliberate_deletion_not_warned():
    head = doc(BASE[0], BASE[1], "검수는 5일 안에 한다.", BASE[3])  # HEAD가 검수 수정
    mine = doc(BASE[0], BASE[1], BASE[3])                           # 나는 검수 문단을 지움
    assert not check_overwrite(doc(*BASE), head, mine).has_losses


def test_head_move_only_not_warned():
    head = doc(BASE[1], BASE[0], BASE[2], BASE[3])
    assert not check_overwrite(doc(*BASE), head, doc(*BASE)).has_losses


# ───────────── 실제 HWPX 문서 ─────────────

_B = Path(__file__).resolve().parents[4] / "data/docset/1_문서세트/26.11.20구매B"


@pytest.mark.skipif(not (_B / "v4/04_구매정책기준서.hwpx").exists(), reason="data/ 샘플 없음")
def test_real_hwpx_versions():
    from app.pipeline.parsing.hwp.document import HwpxParser

    v3, v4 = (HwpxParser().parse(str(_B / v / "04_구매정책기준서.hwpx")) for v in ("v3", "v4"))
    d = diff_documents(v3, v4)
    assert d.has_changes and not diff_documents(v4, v4).has_changes
    # 기준 v3 파일을 그대로 다시 내면 v3 → v4 변경이 모두 사라진다
    lost = check_overwrite(v3, v4, v3)
    substantive = [c for c in d.changes
                   if not ((c.old and c.old.meta) or (c.new and c.new.meta))
                   and not (c.type == ChangeType.MOVED and c.old.norm == c.new.norm)]
    assert substantive and len(lost.losses) == len(substantive)
    assert not check_overwrite(v3, v4, v4).has_losses


# ───────────── 셀 단위·메타 ─────────────

def table(rows: list[tuple[str, ...]], columns: tuple[str, ...], path=("2. 기능 요구사항",), sheet=None) -> ParsedDocument:
    blocks = tuple(
        Block(BlockKind.TABLE_ROW, Location(index=0, sheet=sheet, row=i + 2),
              "  |  ".join(f"{c}: {v}" for c, v in zip(columns, r) if v),
              heading_path=path, context=", ".join(columns), table_columns=columns, table_rows=(r,))
        for i, r in enumerate(rows)
    )
    return ParsedDocument(blocks=blocks, source_format="xlsx")


COLS = ("요구사항 ID", "요구사항명", "상세 설명", "우선순위")


def test_modified_row_split_into_cells():
    old = table([("FR-003", "로그인", "5회 연속 틀리면 잠금", "상"), ("FR-004", "로그아웃", "30분 미사용 시", "중")], COLS)
    new = table([("FR-003", "로그인", "3회 연속 틀리면 잠금", "상"), ("FR-004", "로그아웃", "30분 미사용 시", "중")], COLS)
    d = diff_documents(old, new)
    assert [(c.column, c.old, c.new) for c in d.changes[0].cells] == [("상세 설명", "5회 연속 틀리면 잠금", "3회 연속 틀리면 잠금")]
    assert to_rows(d) == [{"유형": "수정", "위치": "2. 기능 요구사항 > FR-003", "항목": "상세 설명",
                           "이전 값": "5회 연속 틀리면 잠금", "이후 값": "3회 연속 틀리면 잠금"}]


def test_added_row_lists_filled_cells():
    old = table([("FR-003", "로그인", "설명 A", "상")], COLS)
    new = table([("FR-003", "로그인", "설명 A", "상"), ("FR-040", "알림", "", "하")], COLS)
    cells = diff_documents(old, new).changes[0].cells
    assert [c.column for c in cells] == ["요구사항 ID", "요구사항명", "우선순위"]


def test_meta_rows_flagged_and_filtered():
    cover = ("항목", "내용")
    old = table([("문서 버전", "v3"), ("작성자", "류정민")], cover, path=())
    new = table([("문서 버전", "v4"), ("작성자", "류정민")], cover, path=())
    d = diff_documents(old, new)
    assert d.changes[0].old.meta
    assert to_rows(d, include_meta=False) == []
    history = ("버전", "일자", "변경 내용", "작성자")
    h = diff_documents(table([("v1", "2026-10-01", "최초", "A")], history),
                       table([("v1", "2026-10-01", "최초", "A"), ("v2", "2026-11-01", "한도 변경", "B")], history))
    assert h.changes[0].new.meta


def test_meta_changes_not_warned_in_overwrite_check():
    cover = ("항목", "내용")
    base = table([("문서 버전", "v1"), ("승인자", "A")], cover, path=())
    head = table([("문서 버전", "v2"), ("승인자", "B")], cover, path=())
    mine = table([("문서 버전", "v3"), ("승인자", "A")], cover, path=())
    assert not check_overwrite(base, head, mine).has_losses


def test_mine_built_on_head_then_edited_is_not_conflict():
    base = doc("발주 한도는 500만 원이고 결재는 팀장이 한다.")
    head = doc("발주 한도는 1,000만 원이고 결재는 팀장이 한다.")
    mine = doc("발주 한도는 1,000만 원이고 결재는 본부장이 한다.")   # HEAD 값을 받고 결재자만 바꿈
    assert not check_overwrite(base, head, mine).has_losses
    other = doc("발주 한도는 700만 원이고 결재는 팀장이 한다.")       # HEAD를 모르고 다르게 고침
    assert [l.kind for l in check_overwrite(base, head, other).losses] == [LossKind.CONFLICT]
