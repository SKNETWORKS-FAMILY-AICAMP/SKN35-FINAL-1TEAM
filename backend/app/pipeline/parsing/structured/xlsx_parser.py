"""XLSX: openpyxl로 시트를 읽어 표 영역을 나눈다.

영역 분리·병합 처리는 xlsx_tables.py, 표 해석은 table_grid.py를 그대로 쓴다.
읽지 않는 것: 숨긴 시트·행·열, 메모, 그림·차트·도형의 글자.
"""

from collections import Counter
from dataclasses import replace
from itertools import count

from app.pipeline.models import Block, BlockKind, Location

from .base import FormatParser
from .table_grid import structured_blocks
from .xlsx_tables import HIDDEN_WARNING, read_workbook


class XlsxParser(FormatParser):
    """Prefer declared worksheet tables and otherwise infer regions from cells."""

    name = "new2-xlsx"
    extensions = ("xlsx",)
    _package = "openpyxl"

    # 시트에서 읽은 제목, 문단, 표를 위치 정보가 있는 블록으로 바꾼다.
    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        parts, found = read_workbook(path)
        warnings.extend(found)
        return self._blocks(parts)

    # 숨긴 행까지 읽은 결과에만 있는 블록 (숨긴 열은 계속 뺀다). 숨긴 값이 있을 때만 다시 읽는다.
    def _read_hidden(self, path: str, blocks: list[Block], warnings: list[str]) -> list[Block]:
        if not any(HIDDEN_WARNING in w for w in warnings):
            return []
        visible = Counter((b.kind, b.text) for b in blocks)
        out = []
        for block in self._blocks(read_workbook(path, include_hidden_rows=True)[0]):
            key = (block.kind, block.text)
            if visible[key]:
                visible[key] -= 1
            else:
                out.append(block)
        return out

    def _blocks(self, parts) -> list[Block]:
        blocks: list[Block] = []
        sequence = count()
        headings = {}
        for part in parts:
            location = Location(sheet=part.sheet, row=part.row, sheet_number=part.sheet_number)
            if part.grid is None:
                kind = BlockKind.HEADING if part.is_heading else BlockKind.PARAGRAPH
                if part.is_heading:
                    headings[part.sheet] = (part.text,)
                blocks.append(Block(kind, location, part.text, heading_path=headings.get(part.sheet, ())))
                continue
            table = structured_blocks(
                part.grid, location, headings.get(part.sheet, ()), sequence.__next__,
                prefix="열 ", loose_title=True,
                row_numbers=part.row_numbers, column_numbers=part.column_numbers,
            )
            if part.title_row is not None:
                table[0] = replace(table[0], location=replace(table[0].location, row=part.title_row))
            blocks.extend(table)
        return blocks
