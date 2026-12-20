"""Excel 시트를 openpyxl로 직접 읽어 표 영역을 나눈다.

값이나 테두리가 이어진 칸을 한 영역으로 보고, 표 중간의 빈 행은 다시 이어 붙인다.
숨긴 시트·행·열은 읽지 않는다.
"""

import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from statistics import median

from lxml import etree
from openpyxl import load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils.cell import (
    column_index_from_string,
    get_column_letter,
    range_boundaries,
)

from .base import ParseError
from .table_grid import (
    Grid,
    GridCell,
    adjust_lightness,
    data_pattern,
    is_caption,
    is_red,
    plain,
    rich_text,
    theme_colors,
)
from .xlsx_formula import Unsupported, compare, evaluate, scalar, truth

_MAX_GAP = 2    # 이 줄 수까지의 빈 행은 표 안의 빈 행일 수 있다
# Excel의 소수 자릿수는 30까지다. 더 긴 서식은 따르지 않는다.
_NUMBER_FORMAT = re.compile(r"^(?:#,##)?0(?:\.(?P<decimals>0{1,30}))?(?P<percent>%?)$")
# 병합·링크 범위와 표 영역의 칸 수 상한. 파일은 작아도 범위가 크면 파싱이 끝나지 않는다.
# shortcut: 임의로 잡은 값, 실제 산출물이 걸리면 조정한다.
_MAX_RANGE_CELLS = 200_000      # openpyxl이 칸을 실제로 만드는 범위의 합
_MAX_TABLE_CELLS = 1_000_000    # 시트 하나에서 훑는 표 영역의 합


@dataclass
class SheetPart:
    sheet: str
    row: int                            # 원본 첫 행 번호
    text: str = ""                      # 표가 아닌 홑 칸
    grid: Grid | None = None
    row_numbers: list[int] | None = None
    column_numbers: list[int] | None = None
    title_row: int | None = None        # 표 밖 제목의 원본 행 번호
    is_heading: bool = False
    sheet_number: int | None = None


# 셀 값을 화면 표시 서식에 가까운 글자로 바꾼다.
def _format(value, number_format: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time() else value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    # 퍼센트와 소수 자릿수 지정 서식은 화면에 보이는 대로 읽는다.
    shown = _NUMBER_FORMAT.match((number_format or "").split(";")[0])
    if isinstance(value, (int, float)) and shown and (shown["decimals"] or shown["percent"]):
        percent = shown["percent"]
        return f"{value * (100 if percent else 1):.{len(shown['decimals'] or '')}f}{percent}"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.15g}"
    return str(value).strip()


# Excel의 테마 색 번호 순서. 앞의 네 개는 테마 XML과 밝은/어두운 순서가 반대다.
_THEME_ORDER = ("lt1", "dk1", "lt2", "dk2", *(f"accent{n}" for n in range(1, 7)), "hlink", "folHlink")


def _marks(font, palette: dict[str, str]) -> tuple[bool, bool]:
    """글꼴의 (취소선, 빨강)."""
    if font is None:
        return False, False
    color, value = font.color, None
    if color is not None and color.type == "rgb":
        value = color.rgb
    elif color is not None and color.type == "indexed" and color.indexed < len(COLOR_INDEX):
        value = COLOR_INDEX[color.indexed]
    elif color is not None and color.type == "theme" and 0 <= color.theme < len(_THEME_ORDER):  # noqa: SIM102 (조건 단계를 나눠 두는 편이 읽기 쉽다)
        if base := palette.get(_THEME_ORDER[color.theme]):
            tint = color.tint or 0
            value = adjust_lightness(base, 1 + tint) if tint < 0 else adjust_lightness(base, 1 - tint, tint)
    return bool(font.strike), is_red(value)


_COMPARE = {
    "equal": "=", "notEqual": "<>", "greaterThan": ">", "greaterThanOrEqual": ">=",
    "lessThan": "<", "lessThanOrEqual": "<=",
}
_TEXT_RULES = {
    "containsText": lambda v, t: t in v, "notContainsText": lambda v, t: t not in v,
    "beginsWith": lambda v, t: v.startswith(t), "endsWith": lambda v, t: v.endswith(t),
}


def _rule_matches(rule, value, values: list, solve, stats: dict) -> bool:
    """조건부 서식 규칙이 값에 적용되는지. 계산할 수 없으면 Unsupported."""
    text = "" if value is None else str(value).casefold()
    if rule.type == "expression" and rule.formula:
        return truth(solve(rule.formula[0]))
    if rule.type in _TEXT_RULES and rule.text is not None:
        return _TEXT_RULES[rule.type](text, rule.text.casefold())
    if rule.type in ("containsBlanks", "notContainsBlanks"):
        return (not text.strip()) == (rule.type == "containsBlanks")
    if rule.type in ("containsErrors", "notContainsErrors"):
        return text.startswith("#") == (rule.type == "containsErrors")
    if rule.type in ("duplicateValues", "uniqueValues"):
        if "counts" not in stats:       # 규칙마다 한 번만 센다.
            stats["counts"] = Counter(str(other).casefold() for other in values)
        return bool(text) and (stats["counts"][text] > 1) == (rule.type == "duplicateValues")
    if rule.type == "cellIs" and rule.formula:
        if value is None:
            return False
        current = scalar(value)     # 날짜는 Excel의 일련번호로 비교한다.
        wanted = [solve(formula) for formula in rule.formula]
        if rule.operator in ("between", "notBetween") and len(wanted) == 2:
            low, high = sorted(wanted) if all(isinstance(w, float) for w in wanted) else wanted
            inside = compare(">=", current, low) is True and compare("<=", current, high) is True
            return inside == (rule.operator == "between")
        if rule.operator in _COMPARE:
            return compare(_COMPARE[rule.operator], current, wanted[0]) is True
    if rule.type in ("top10", "aboveAverage") and not rule.stdDev:
        if "numbers" not in stats:
            stats["numbers"] = sorted(n for v in values if isinstance(n := scalar(v), float))
            stats["sum"] = sum(stats["numbers"])
        numbers, value = stats["numbers"], scalar(value)
        if not isinstance(value, float) or not numbers:
            return False
        if rule.type == "aboveAverage":
            average = stats["sum"] / len(numbers)
            if rule.equalAverage and value == average:
                return True
            return value < average if rule.aboveAverage is False else value > average
        count = rule.rank or 10
        if rule.percent:
            count = max(len(numbers) * count // 100, 1)
        count = min(count, len(numbers))
        return value <= numbers[count - 1] if rule.bottom else value >= numbers[-count]
    raise Unsupported(f"지원하지 않는 조건부 서식: {rule.type}")


def _conditional_marks(sheet, stored: dict, palette, workbook) -> tuple[dict, bool]:
    """({좌표: (취소선, 빨강)}, 계산하지 못한 규칙이 있는지)."""
    rules = sorted(
        ((rule, area) for area in sheet.conditional_formatting for rule in area.rules),
        key=lambda pair: pair[0].priority,
    )
    if not any(rule.dxf is not None and any(_marks(rule.dxf.font, palette)) for rule, _ in rules):
        return {}, False

    # 수식이 참조하는 범위의 저장된 셀 값을 목록으로 반환한다.
    def lookup(name, bounds):
        source = workbook[name] if name else sheet
        left, top, right, bottom = bounds
        cells = source._cells       # sheet.cell()은 빈 칸을 새로 만들므로 저장된 칸만 읽는다.
        rows = range(top or 1, (bottom or source.max_row) + 1)
        columns = range(left or 1, (right or source.max_column) + 1)
        if len(rows) * len(columns) > 100_000:
            raise Unsupported("참조 범위가 너무 큼")
        return [getattr(cells.get((r, c)), "value", None) for r in rows for c in columns]

    decided: dict[tuple[int, int], dict] = {}
    stopped, unknown = set(), False
    cache: dict = {}
    for rule, area in rules:
        ranges = area.sqref.ranges
        origin = f"{get_column_letter(min(r.min_col for r in ranges))}{min(r.min_row for r in ranges)}"
        inside = {
            key: cell.value for key, cell in stored.items()
            if any(r.min_row <= key[0] <= r.max_row and r.min_col <= key[1] <= r.max_col for r in ranges)
        }
        values = [value for value in inside.values() if value is not None]
        font = None if rule.dxf is None else rule.dxf.font
        stats: dict = {}
        for (row, column), value in inside.items():
            if (row, column) in stopped:
                continue
            target = f"{get_column_letter(column)}{row}"
            try:
                matched = _rule_matches(
                    rule, value, values,
                    lambda formula: evaluate(formula, origin, target, lookup, (row, column), cache),  # noqa: B023 (같은 반복 안에서 바로 호출된다)
                    stats,
                )
            except (Unsupported, TypeError):
                unknown = unknown or (font is not None and any(_marks(font, palette)))
                continue
            if not matched:
                continue
            # 우선순위가 높은 규칙이 정한 서식은 뒤 규칙이 바꾸지 못한다.
            state = decided.setdefault((row, column), {})
            if font is not None:
                struck, red = _marks(font, palette)
                if font.strike is not None:
                    state.setdefault("strike", struck)
                if font.color is not None:
                    state.setdefault("red", red)
            if rule.stopIfTrue:
                stopped.add((row, column))
    marks = {key: (state.get("strike", False), state.get("red", False)) for key, state in decided.items()}
    return marks, unknown


def _marked(cell, text: str, palette: dict[str, str], extra=(False, False)) -> str:
    """칸 전체, 칸 안 일부, 조건부 서식(extra)의 빨간 글자·취소선을 표시한다."""
    # 글꼴 서식과 조건부 서식 중 하나라도 해당하면 표시한다.
    def both(font):
        return tuple(own or added for own, added in zip(_marks(font, palette), extra))

    if not isinstance(cell.value, CellRichText):
        return rich_text([(*both(cell.font), text)])
    return rich_text(
        (*both(part.font), part.text) if isinstance(part, TextBlock) else (*both(cell.font), part)
        for part in cell.value
    ).strip()


HIDDEN_WARNING = "숨긴 행·열의 값은 읽지 않음"


# 시트에서 숨겨진 행 번호와 열 번호를 모은다.
def _hidden(sheet) -> tuple[set[int], set[int]]:
    rows = {number for number, d in sheet.row_dimensions.items() if d.hidden}
    columns = set()
    for letter, dimension in sheet.column_dimensions.items():
        if dimension.hidden:
            first = dimension.min or column_index_from_string(letter)
            columns.update(range(first, min(dimension.max or first, sheet.max_column) + 1))
    return rows, columns


# 셀의 네 변 중 하나라도 테두리가 그려졌는지 확인한다.
def _bordered(cell) -> bool:
    border = cell.border
    return any(side is not None and side.style for side in (border.left, border.right, border.top, border.bottom))


# 셀 배경에 흰색 외의 단색 채우기가 적용됐는지 확인한다.
def _shaded(cell) -> bool:
    fill = cell.fill
    if fill is None or fill.fill_type != "solid":
        return False
    color = fill.fgColor
    return not (color.type == "rgb" and str(color.rgb).upper().endswith("FFFFFF"))


# 값이나 테두리가 이어진 칸들을 겹치지 않는 사각형 영역으로 묶는다.
def _components(points: set[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    boxes = []
    remaining = set(points)
    while remaining:
        stack = [remaining.pop()]
        top = bottom = stack[0][0]
        left = right = stack[0][1]
        while stack:
            r, c = stack.pop()
            top, bottom, left, right = min(top, r), max(bottom, r), min(left, c), max(right, c)
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if (r + dr, c + dc) in remaining:
                        remaining.remove((r + dr, c + dc))
                        stack.append((r + dr, c + dc))
        boxes.append((top, left, bottom, right))
    # 겹치는 영역은 하나로. 위에서부터 훑으며 아직 닿을 수 있는 영역끼리만 비교한다.
    while True:
        done, active = [], []
        for box in sorted(boxes):
            done += [other for other in active if other[2] < box[0]]
            active = [other for other in active if other[2] >= box[0]]
            while hit := [o for o in active if box[1] <= o[3] and o[1] <= box[3] and o[0] <= box[2]]:
                active = [o for o in active if o not in hit]
                box = (
                    min(o[0] for o in (box, *hit)), min(o[1] for o in (box, *hit)),
                    max(o[2] for o in (box, *hit)), max(o[3] for o in (box, *hit)),
                )
            active.append(box)
        merged = done + active
        if len(merged) == len(boxes):
            return sorted(merged)
        boxes = merged


def _within(points: list[tuple[int, int]], box) -> list[tuple[int, int]]:
    """정렬된 좌표 목록에서 상자 안의 좌표만 꺼낸다. 상자의 행 범위만 훑는다."""
    top, left, bottom, right = box
    found = points[bisect_left(points, (top,)):bisect_left(points, (bottom + 1,))]
    return [point for point in found if left <= point[1] <= right]


def _continues(upper, lower, cells) -> bool:
    """빈 행 아래 영역이 위 표의 이어지는 데이터인지."""
    top, left, bottom, right = upper
    next_top, next_left, _next_bottom, next_right = lower
    if not (0 < next_top - bottom - 1 <= _MAX_GAP and next_left == left and next_right <= right):
        return False
    if bottom == top or right == left:
        return False

    # 지정한 행과 열 범위에서 값이 있는 셀 정보를 모은다.
    def row(number):
        return [cells[number, c] for c in range(left, right + 1) if (number, c) in cells and cells[number, c][0]]

    first = row(next_top)
    header = row(top)
    if len(first) < 2 or len(header) < 2 or any(v[1] or v[2] for v in first):
        # 아래 첫 행이 값 하나(제목)이거나 서식이 있으면(새 헤더) 별개의 표
        if len(first) < 2 or len(header) < 2:
            return False
        if all(v[1] for v in first) or all(v[2] for v in first):
            return False
    if all(v[1] or v[2] for v in header):
        return True
    key = cells.get((next_top, left))
    above = [cells[r, left][0] for r in range(top + 1, bottom + 1) if (r, left) in cells and cells[r, left][0]]
    if not key or not above:
        return False
    kind = data_pattern(key[0])
    return kind is not None and all(data_pattern(value) == kind for value in above)


def _check_ranges(path: str) -> None:
    """openpyxl은 병합·링크 범위의 모든 칸을 만들므로, 전체를 읽기 전에 범위 크기를 확인한다."""
    book = load_workbook(path, read_only=True)      # 읽기 전용은 칸을 만들지 않는다.
    try:
        total = 0
        for sheet in book.worksheets:
            with book._archive.open(sheet._worksheet_path) as xml:
                for _, node in etree.iterparse(xml, tag=("{*}mergeCell", "{*}hyperlink"), resolve_entities=False):
                    if ref := node.get("ref"):
                        left, top, right, bottom = range_boundaries(ref)
                        # 행·열 전체 참조(A:A, 1:1)는 한쪽 경계가 없으므로 시트 끝까지로 본다.
                        # 거꾸로 적은 범위(XFD1:A9)가 음수가 되면 합계가 줄어 제한이 뚫리므로 절댓값으로 센다.
                        width = abs((right or 16_384) - (left or 1)) + 1
                        total += width * (abs((bottom or 1_048_576) - (top or 1)) + 1)
                    node.clear()
                    if total > _MAX_RANGE_CELLS:
                        raise ParseError(f"시트 '{sheet.title}': 병합·링크 범위가 너무 큽니다.")
    finally:
        book.close()


# 보이는 시트를 읽어 제목·문장·표 영역 목록과 경고를 반환한다.
def _merge_table_boxes(boxes, cells, declared):
    """Join adjacent table areas while preserving explicitly declared tables."""
    merged: list[tuple[int, int, int, int]] = []
    near: list[int] = []    # 아래 영역이 이어질 수 있는 거리에 있는 표
    for box in boxes:
        near = [i for i in near if box[0] - merged[i][2] - 1 <= _MAX_GAP]
        target = next((i for i in near if _continues(merged[i], box, cells)), None)
        if target is None:
            near.append(len(merged))
            merged.append(box)
        else:
            upper = merged[target]
            merged[target] = (upper[0], upper[1], box[2], upper[3])

    merged = sorted(dict.fromkeys([*merged, *declared]))
    return merged


def read_workbook(path: str, *, include_hidden_rows: bool = False) -> tuple[list[SheetPart], list[str]]:
    _check_ranges(path)
    values = load_workbook(path, data_only=True, rich_text=True)
    palette = theme_colors(values.loaded_theme)
    formulas = None
    parts: list[SheetPart] = []
    warnings: list[str] = []
    for sheet in values.worksheets:
        if sheet.sheet_state != "visible":
            continue
        hidden_rows, hidden_columns = _hidden(sheet)
        if include_hidden_rows:
            hidden_rows = set()
        merges = []
        for area in sheet.merged_cells.ranges:
            merges.append((area.min_row, area.min_col, area.max_row, area.max_col))
        # iter_rows()는 마지막 칸까지의 빈 칸을 모두 만들므로 저장된 칸만 읽는다.
        stored = dict(sorted(sheet._cells.items()))
        if any(r in hidden_rows or c in hidden_columns for (r, c), cell in stored.items() if cell.value is not None):
            warnings.append(f"시트 '{sheet.title}': {HIDDEN_WARNING}")
        # 저장된 계산값이 없는 수식은 수식 문자열을 대신 쓴다.
        if formulas is None:
            formulas = load_workbook(path, data_only=False)
        source = formulas[sheet.title]

        # 숨긴 행·열을 뺀 화면상의 좌표
        tables = [(range_boundaries(table.ref), table.headerRowCount or 0)
                  for table in source.tables.values()]
        used_rows = sorted({r for r, _ in stored} | {r for m in merges for r in (m[0], m[2])}
                           | {bounds[3] for bounds, _ in tables})
        used_columns = sorted({c for _, c in stored} | {c for m in merges for c in (m[1], m[3])}
                              | {bounds[2] for bounds, _ in tables})
        if not used_rows:
            continue
        row_numbers = [r for r in range(1, used_rows[-1] + 1) if r not in hidden_rows]
        column_numbers = [c for c in range(1, used_columns[-1] + 1) if c not in hidden_columns]
        row_of = {number: i for i, number in enumerate(row_numbers)}
        column_of = {number: i for i, number in enumerate(column_numbers)}

        cells: dict[tuple[int, int], tuple[str, bool, bool]] = {}    # (글자, 굵게, 음영)
        occupied: set[tuple[int, int]] = set()
        # 병합의 기준 칸만 숨겨졌으면 화면에 보이는 첫 칸에서 그 값을 읽는다.
        shown = dict(stored)
        for min_row, min_column, max_row, max_column in merges:
            row = next((r for r in range(min_row, max_row + 1) if r in row_of), None)
            column = next((c for c in range(min_column, max_column + 1) if c in column_of), None)
            if row and column and (min_row, min_column) in stored:
                shown[row, column] = stored[min_row, min_column]
        conditional, unknown = _conditional_marks(sheet, stored, palette, values)
        if unknown:
            warnings.append(f"시트 '{sheet.title}': 계산할 수 없는 조건부 서식의 색·취소선은 읽지 않음")
        for (r, c), cell in shown.items():
            if r not in row_of or c not in column_of:
                continue
            text = _format(cell.value, cell.number_format)
            if cell.value is None:
                formula = source.cell(cell.row, cell.column).value
                if isinstance(formula, str) and formula.startswith("="):
                    text = formula
                    warnings.append(f"시트 '{sheet.title}' {cell.coordinate}: 계산값이 없어 수식을 그대로 읽음")
            if text:
                text = _marked(cell, text, palette, conditional.get((cell.row, cell.column), (False, False)))
                cells[row_of[r], column_of[c]] = (text, bool(cell.font and cell.font.bold), _shaded(cell))
            if text or _bordered(cell):
                occupied.add((row_of[r], column_of[c]))

        declared = {}
        for (left, top, right, bottom), header_rows in tables:
            rows = [row_of[r] for r in range(top, bottom + 1) if r in row_of]
            columns = [column_of[c] for c in range(left, right + 1) if c in column_of]
            if rows and columns:
                header = sum(r in row_of for r in range(top, top + header_rows))
                declared[rows[0], columns[0], rows[-1], columns[-1]] = header
        if declared:
            occupied = {
                (r, c) for r, c in occupied
                if not any(top <= r <= bottom and left <= c <= right for top, left, bottom, right in declared)
            }

        spans: dict[tuple[int, int], tuple[int, int]] = {}
        for min_row, min_column, max_row, max_column in merges:
            rows = [row_of[r] for r in range(min_row, max_row + 1) if r in row_of]
            columns = [column_of[c] for c in range(min_column, max_column + 1) if c in column_of]
            if not rows or not columns:
                continue
            anchor = (rows[0], columns[0])
            cells.setdefault(anchor, ("", False, False))
            spans[anchor] = (rows[-1] + 1, columns[-1] + 1)
            if not any(top <= anchor[0] <= bottom and left <= anchor[1] <= right
                       for top, left, bottom, right in declared):
                occupied.update((r, c) for r in rows for c in columns)

        filled = sorted(cells)
        valued = sorted(occupied & cells.keys())
        anchors = sorted(spans)
        boxes = []
        for area in _components(occupied):
            held = _within(valued, area)
            if not held:
                continue
            ends = [spans.get(p, (p[0] + 1, p[1] + 1)) for p in held]
            boxes.append((
                min(r for r, _ in held), min(c for _, c in held),
                max(e[0] for e in ends) - 1, max(e[1] for e in ends) - 1,
            ))
        boxes.sort()

        merged = _merge_table_boxes(boxes, cells, declared)
        if sum((b - t + 1) * (r - l + 1) for t, l, b, r in merged) > _MAX_TABLE_CELLS:
            raise ParseError(f"시트 '{sheet.title}': 표 영역이 너무 넓습니다. 멀리 떨어진 칸이나 큰 표 범위를 정리해 주세요.")

        # 표 바로 위에 홀로 있는 칸은 그 표의 제목
        titles: dict[tuple[int, int, int, int], tuple[str, int]] = {}    # 표 → (제목, 화면 행)
        singles = [b for b in merged if b not in declared and len(_within(filled, b)) == 1]
        lone = set(singles)
        tables_at: dict[tuple[int, int], tuple[int, int, int, int]] = {}    # (첫 행, 첫 열) → 여러 열 표
        for b in merged:
            if b not in lone and b[3] > b[1]:
                tables_at.setdefault((b[0], b[1]), b)
        sizes = [float(cell.font.sz) for cell in stored.values() if cell.value is not None and cell.font.sz]
        baseline = median(sizes) if sizes else 11

        # 셀의 텍스트와 서식을 보고 시트의 제목인지 판단한다.
        def is_heading(row, column):
            cell = sheet.cell(row_numbers[row], column_numbers[column])  # noqa: B023 (같은 반복 안에서 바로 호출된다)
            text = cells[row, column][0]  # noqa: B023 (같은 반복 안에서 바로 호출된다)
            if not text or len(plain(text)) > 100 or is_caption(text):
                return False
            if cell.style in {"Title", "Heading 1", "Heading 2", "Heading 3", "Heading 4"}:
                return True
            span = spans.get((row, column))  # noqa: B023 (같은 반복 안에서 바로 호출된다)
            return bool(
                span and span[1] > column + 1 and cell.alignment.horizontal in {"center", "centerContinuous"}
                and cell.font.sz and float(cell.font.sz) >= max(16, 1.35 * baseline)  # noqa: B023 (같은 반복 안에서 바로 호출된다)
                and not plain(text).endswith(".")
            )

        for single in singles:
            if is_heading(single[0], single[1]):
                continue
            below = (tables_at.get((single[2] + 1, single[1])) or tables_at.get((single[2] + 2, single[1])))
            if below is not None and below not in titles:
                titles[below] = (cells[single[0], single[1]][0], single[0])

        used_titles = {(row, box[1]) for box, (_, row) in titles.items()}
        for box in merged:
            top, left, bottom, right = box
            if box in lone:
                text = cells[top, left][0]
                if (top, left) not in used_titles:
                    parts.append(SheetPart(sheet.title, row_numbers[top], text=text, is_heading=is_heading(top, left)))
                continue
            held = _within(filled, box)
            if box not in declared and len({r for r, _ in held}) == len(held) and all(
                spans.get(p, (0, p[1] + 1))[1] - p[1] > 1 for p in held
            ):
                # 가로 병합한 줄만 쌓인 영역은 표가 아니라 제목과 안내 문구다.
                parts.extend(
                    SheetPart(sheet.title, row_numbers[r], text=cells[r, c][0], is_heading=is_heading(r, c))
                    for r, c in held
                )
                continue
            grid_cells = []
            covered = set()
            for r, c in _within(anchors, box):
                end_row, end_column = spans[r, c]
                covered.update(
                    (i, j) for i in range(r, end_row) for j in range(c, end_column) if (i, j) != (r, c)
                )
            for r in range(top, bottom + 1):
                for c in range(left, right + 1):
                    if (r, c) in covered:
                        continue
                    if (r, c) not in cells and not (r == top and (box in declared or (r, c) in occupied)):
                        continue
                    text, bold, shaded = cells.get((r, c), ("", False, False))
                    end_row, end_column = spans.get((r, c), (r + 1, c + 1))
                    grid_cells.append(GridCell(
                        r - top, c - left, min(end_row, bottom + 1) - top,
                        min(end_column, right + 1) - left, text, bold, shaded,
                    ))
            title, title_row = titles.get(box, ("", None))
            parts.append(SheetPart(
                sheet.title, row_numbers[top], grid=Grid(
                    bottom - top + 1, right - left + 1, grid_cells, title=title,
                    header_hint=declared.get(box), hint_is_explicit=box in declared,
                ),
                row_numbers=row_numbers[top:bottom + 1], column_numbers=column_numbers[left:right + 1],
                title_row=None if title_row is None else row_numbers[title_row],
            ))
    sheet_order = {name: index for index, name in enumerate(values.sheetnames, start=1)}
    for part in parts:
        part.sheet_number = sheet_order[part.sheet]
    return sorted(parts, key=lambda part: (sheet_order[part.sheet], part.row)), warnings
