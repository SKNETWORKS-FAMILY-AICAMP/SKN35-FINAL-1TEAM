"""쪽을 넘어 이어지는 PDF 표 (판정팀 SB-10: 테스트계획서 '인수' 행이 2쪽으로 넘어가며 다른 표로 읽힌 문제)."""

from itertools import count

from app.pipeline.diff.diff import cell_changes, paragraph_refs
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument
from app.pipeline.parsing.structured.pdf_tables import _docling_spacing
from app.pipeline.parsing.structured.table_grid import (
    Grid,
    GridCell,
    _paged_table_blocks,
)

HEADER = ("단계", "목적", "수행 주체", "기간", "진입 기준", "종료 기준")
# 1쪽 조각은 Docling 칸(글자 상자), 2쪽 조각은 좌표로 다시 만든 칸(칸 경계)이라 상자 크기가 다르다
TEXT_BOXES = [(51, 59), (66.5, 134.5), (150.9, 266.9), (275.7, 327.7), (336.3, 408.3), (461.1, 541.1)]
CELL_BOXES = [(48.5, 63), (64, 147.5), (148.5, 272.5), (273, 333), (334, 458), (458.5, 547)]


def grid(rows, xs, top):
    cells = [
        GridCell(r, c, r + 1, c + 1, text, bold=False, box=(xs[c][0], top + r * 20, xs[c][1], top + r * 20 + 10))
        for r, row in enumerate(rows) for c, text in enumerate(row)
    ]
    return Grid(len(rows), len(rows[0]), cells)


def emit(fragments):
    """조각들을 파서처럼 차례로 낸다 (사이에 다른 블록 없음)."""
    blocks, previous, numbers = [], None, count()
    for page, fragment, box in fragments:
        made, previous = _paged_table_blocks(fragment, Location(page=page), box, ("2. 테스트 단계",),
                                             lambda: next(numbers), previous, blocks)
        blocks.extend(made)
    return blocks


PAGE1 = grid([HEADER, ("이행", "정합성", "DA, QA", "03-08 ~ 04-09", "이행 완료", "대사 0건")], TEXT_BOXES, 605)
PAGE2 = grid([("인수", "현업 확인", "구매팀", "03-15 ~ 03-26", "통합·연계 종료", "인수 확인서")], CELL_BOXES, 47)


def test_unstyled_row_on_next_page_continues_the_table():
    blocks = emit([(1, PAGE1, (47, 605, 548, 772)), (2, PAGE2, (47, 47, 548, 76))])
    last = blocks[-1]
    assert last.location.page == 2
    assert last.table_columns == HEADER  # '열1…열6'이 아니라 1쪽 머리글을 잇는다
    assert last.table_number == blocks[0].table_number
    assert last.text.startswith("단계: 인수")


def test_wider_previous_box_still_continues_when_columns_line_up():
    # 아키텍처설계서 v2: 2쪽 표 상자의 오른쪽 끝만 32pt 넓게 잡혀 3쪽 행이 새 표(첫 행 = 머리글)로 읽혔다
    blocks = emit([(1, PAGE1, (47, 605, 580, 772)), (2, PAGE2, (47, 47, 548, 76))])
    last = blocks[-1]
    assert last.table_columns == HEADER
    assert last.table_number == blocks[0].table_number
    assert last.text.startswith("단계: 인수")


def test_shifted_left_edge_starts_a_new_table_even_if_columns_line_up():
    blocks = emit([(1, PAGE1, (47, 605, 548, 772)), (2, PAGE2, (70, 47, 548, 76))])
    assert blocks[-1].table_columns != HEADER


def test_columns_that_do_not_line_up_start_a_new_table():
    shifted = [(x0 + 40, x1 + 40) for x0, x1 in CELL_BOXES[:-1]] + [CELL_BOXES[-1]]
    other = grid([("인수", "현업 확인", "구매팀", "03-15 ~ 03-26", "통합·연계 종료", "인수 확인서")], shifted, 47)
    blocks = emit([(1, PAGE1, (47, 605, 548, 772)), (2, other, (47, 47, 548, 76))])
    assert blocks[-1].table_columns != HEADER


def test_one_letter_lines_are_joined_like_rebuilt_cells():
    def chars(*lines):
        return [{"text": ch, "x0": 51 + i * 8, "x1": 59 + i * 8, "top": 52 + n * 11, "bottom": 60 + n * 11,
                 "size": 8, "bold": False} for n, line in enumerate(lines) for i, ch in enumerate(line)]

    assert _docling_spacing("인 수", chars("인", "수")) == "인수"
    assert _docling_spacing("대상 팀", chars("대상", "팀")) == "대상 팀"  # 두 글자 줄이 있으면 그대로
    assert _docling_spacing("A B", chars("A", "B")) == "A B"  # 한글만


def test_row_key_spacing_only_change_reports_that_cell_only():
    def ref(key):
        row = (key, "현업 확인", "구매팀", "03-15 ~ 03-26", "통합·연계 종료", "인수 확인서")
        b = Block(BlockKind.TABLE_ROW, Location(page=2), "  |  ".join(f"{h}: {v}" for h, v in zip(HEADER, row, strict=True)),
                  table_columns=HEADER, table_rows=(row,))
        return paragraph_refs(ParsedDocument(blocks=(b,), source_format="pdf"))[0]

    changes = cell_changes(ref("인 수"), ref("인수"))
    assert [(c.column, c.old, c.new) for c in changes] == [("단계", "인 수", "인수")]
