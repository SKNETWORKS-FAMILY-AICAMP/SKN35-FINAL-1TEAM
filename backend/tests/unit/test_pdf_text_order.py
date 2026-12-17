"""PDF 글자를 그리는 순서가 화면 순서와 달라도 같게 읽는다 (diff 경계 N-10: 그리는 순서만 뒤집은 PDF에서
여러 줄 문단·표 칸의 줄이 뒤바뀌어 가짜 수정 10건이 나왔다)."""

from app.pipeline.parsing.structured.pdf_tables import (
    reorder_by_position,
    restore_cell_text,
)
from app.pipeline.parsing.structured.table_grid import Grid, GridCell


def chars(lines, left=10.0, top=10.0):
    """줄마다 글자 상자를 만든다. 글자 폭 8, 줄 높이 12, 공백은 띄운 칸만큼 건너뛴다."""
    out = []
    for n, line in enumerate(lines):
        for i, ch in enumerate(line):
            if ch != " ":
                out.append({"text": ch, "x0": left + i * 8, "x1": left + i * 8 + 7, "top": top + n * 12,
                            "bottom": top + n * 12 + 9, "size": 9, "bold": False})
    return out


def test_lines_drawn_in_reverse_are_read_top_to_bottom():
    glyphs = chars(["모든 포털 API는 강제한다.", "403을 돌려 준다."])
    box = (0, 0, 400, 40)
    assert reorder_by_position("403을 돌려 준다. 모든 포털 API는 강제한다.", glyphs, box) == \
        "모든 포털 API는 강제한다. 403을 돌려 준다."


def test_text_with_other_glyphs_is_left_as_docling_read_it():
    glyphs = chars(["모든 포털 API는 강제한다."])
    assert reorder_by_position("모든 포털 API는 강제한다", glyphs, (0, 0, 400, 40)) == "모든 포털 API는 강제한다"
    assert reorder_by_position("완전히 다른 글", glyphs, (0, 0, 400, 40)) == "완전히 다른 글"


def two_cells(left_text, left_lines, right_text, right_lines):
    left = GridCell(0, 0, 1, 1, left_text, box=(0, 0, 200, 40))
    right = GridCell(0, 1, 1, 2, right_text, box=(200, 0, 400, 40))
    glyphs = chars(left_lines) + chars(right_lines, left=210)
    return Grid(1, 2, [left, right]), glyphs


def test_reordered_cell_and_word_moved_to_neighbor_are_restored():
    # 왼쪽 칸: 줄이 뒤바뀌고 '경과'를 잃음 / 오른쪽 칸: 줄바꿈된 '경과'를 잘못 받음
    grid, glyphs = two_cells("시 변경 안내 30분 잠금, 90일", ["30분 잠금, 90일", "경과 시 변경 안내"],
                             "경과 SFR-003", ["SFR-003"])
    assert restore_cell_text(grid, (0, 0, 400, 40), glyphs) == []
    assert [cell.text for cell in grid.cells] == ["30분 잠금, 90일 경과 시 변경 안내", "SFR-003"]


def test_glyph_on_cell_border_does_not_cut_a_word():
    # 'cost'의 't'가 칸 경계에 걸려 옆 칸 좌표로 잡혀도 'cos'로 바꾸지 않는다
    grid, glyphs = two_cells("cost 12", ["cos 12"], "SER", ["t SER"])
    restore_cell_text(grid, (0, 0, 400, 40), glyphs)
    assert grid.cells[0].text == "cost 12"
