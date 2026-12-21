"""형식과 무관한 표 모델과 후처리 (헤더·제목 판정, 열 이름, 중첩 표 → Block).

형식별 모듈(docx/pptx/pdf/xlsx_tables.py)은 원본에서 Grid만 만들고,
"어디까지가 헤더인가, 행을 어떻게 문장으로 푸는가"는 여기 한 곳에서 정한다.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping
from colorsys import hls_to_rgb, rgb_to_hls
from dataclasses import dataclass, field, replace
from itertools import groupby, pairwise

from lxml import etree
from openpyxl.utils.cell import get_column_letter

from app.pipeline.models import Block, BlockKind, Location, TableCell


@dataclass
class GridCell:
    row: int            # 0부터, end_*는 미포함
    column: int
    end_row: int
    end_column: int
    text: str = ""
    bold: bool | None = None    # 글자가 없으면 None
    shaded: bool = False
    children: list[Grid] = field(default_factory=list)    # 칸 안의 표
    box: tuple[float, float, float, float] | None = None    # PDF 원본 좌표


@dataclass
class Grid:
    rows: int
    columns: int
    cells: list[GridCell]
    title: str = ""
    header_hint: int | None = None  # 원본이 알려준 헤더 행 수. None = 정보 없음
    hint_is_explicit: bool = False  # True면 사용자가 직접 지정한 값 (Word '머리글 행 반복')


_CAPTION = re.compile(r"^\s*[\[<〈【(]?\s*(?:표|Table|TABLE)\s*[\dIVX]+(?:[-.]\d+)*(?:[\]>〉】).:]|\s|$)")
# 첫 칸이 이런 값이면 열 이름이 아니라 데이터일 가능성이 크다.
_NUMBERED_ITEM = re.compile(r"^(\d+)[.)]\s+(.+)", re.DOTALL)
_DATA_PATTERNS = (
    re.compile(r"^[+-]?[\d,]+(?:\.\d+)?%?$"),                    # 숫자
    re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}.*$"),            # 날짜
    re.compile(r"^[A-Za-z]{1,6}[-_]?\d{1,6}(?:[-_.]\d+)*$"),     # ID (A01, FR-001)
    _NUMBERED_ITEM,                                             # 번호 목록
)
# 두 열짜리 '항목: 값' 표에서 첫 칸에 흔히 오는 이름
_KEY_LABELS = {
    "프로젝트명", "문서명", "문서번호", "문서버전", "문서상태", "작성자", "작성일", "작성팀",
    "최초작성일", "최종수정일", "검토자", "승인자", "발주처", "수행사", "공개범위", "버전", "담당자",
}
_GENERIC_HEADERS = {"내용", "값", "설명", "비고", "정보", "상세", "이름", "일자"} | _KEY_LABELS
_XLSX_HEADERS = _GENERIC_HEADERS | {
    "코드", "변경내용", "구분", "항목", "날짜", "이메일", "기능", "역할",
    "code", "label", "name", "email", "date", "version", "description",
}
_MATRIX_MARKS = {"O", "○", "△", "X", "×", "✓", "✔", "✗", "●", "–", "-"}


# 변경 표시로 쓰는 빨간 글자와 취소선. 모든 형식이 같은 표시를 쓴다.
_MARKS = re.compile(r"</?red>|~~")


def is_red(color: str | None) -> bool:
    """'FF0000', 'C00000' 같은 빨강 계열 RGB(앞의 투명도 두 자리는 무시)인지."""
    try:
        r, g, b = bytes.fromhex(str(color)[-6:])
    except ValueError:      # 'auto', 값 없음 등
        return False
    return r >= 0x80 and max(g, b) <= r * 0.45


def theme_colors(xml: bytes | None) -> dict[str, str]:
    """Office 테마 XML의 색상표 {이름(dk1, accent2 …): RGB}."""
    if not xml:
        return {}
    root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False))
    scheme = root.find(".//{*}clrScheme")
    colors = {}
    for entry in () if scheme is None else scheme.iterchildren("{*}*"):
        for color in entry.iterchildren("{*}srgbClr", "{*}sysClr"):
            if value := color.get("val" if color.tag.endswith("srgbClr") else "lastClr"):
                colors[etree.QName(entry).localname] = value
    return colors


def adjust_lightness(color: str, scale: float = 1.0, offset: float = 0.0) -> str:
    """테마 색의 '더 밝게/어둡게'를 반영한 RGB. 밝기(L) = L * scale + offset."""
    hue, light, saturation = rgb_to_hls(*(value / 255 for value in bytes.fromhex(color[-6:])))
    light = min(max(light * scale + offset, 0.0), 1.0)
    return "".join(f"{round(value * 255):02X}" for value in hls_to_rgb(hue, light, saturation))


def rich_text(parts) -> str:
    """[(취소선, 빨강, 글자)]를 이어 붙이며 표시를 단다. 같은 서식이 이어지면 한 번만 감싼다."""
    rendered = []
    for (struck, red), group in groupby(parts, key=lambda part: part[:2]):
        text = "".join(part[2] for part in group)
        if text.strip():
            if struck:
                text = f"~~{text}~~"
            if red:
                text = f"<red>{text}</red>"
        rendered.append(text)
    return "".join(rendered)


def plain(text: str) -> str:
    """표 제목·헤더·데이터 판정용으로 표시를 뺀 글자."""
    return _MARKS.sub("", text)


def is_caption(text: str) -> bool:
    """'표 1. …' 같은 표 제목 줄인지. 본문 문장('표 1과 같이 …다.')은 제외한다."""
    text = plain(text).strip()
    return len(text) <= 100 and not text.endswith("다.") and bool(_CAPTION.match(text))


# 텍스트에 해당하는 데이터 패턴의 번호를 찾는다.
def data_pattern(text: str) -> int | None:
    text = plain(text).strip()
    return next((i for i, pattern in enumerate(_DATA_PATTERNS) if pattern.match(text)), None)


# 지정한 행에서 시작하며 텍스트나 중첩 표가 있는 셀을 찾는다.
def _starting(grid: Grid, row: int) -> list[GridCell]:
    return [cell for cell in grid.cells if cell.row == row and (cell.text or cell.children)]


def _styled_rows(grid: Grid, attribute: str, first: int) -> int:
    """first 행부터 서식(굵게·음영)이 이어지는 행 수. 표 전체가 같은 서식이면 단서가 아니다."""
    count = 0
    for row in range(first, grid.rows):
        cells = _starting(grid, row)
        if not cells:
            if count and any(c.row < row < c.end_row for c in grid.cells):
                count += 1
                continue
            break
        enough = len(cells) >= 2 or grid.columns == 1 or cells[0].end_column - cells[0].column > 1 or count > 0
        if not enough or not all(getattr(cell, attribute) is True for cell in cells):
            break
        count += 1
    return count if first + count < grid.rows else 0


# 서식과 첫 행의 데이터 모양으로 머리글 없는 표인지 추정한다.
def _looks_headerless(grid: Grid, first: int) -> bool:
    if grid.rows - first < 2:
        return False
    row = sorted(_starting(grid, first), key=lambda c: c.column)
    if not row or row[0].column != 0:
        return False
    # 첫 열만 굵게/음영 = 왼쪽이 이름인 표
    column = [c for c in grid.cells if c.column == 0 and c.row >= first and c.text]
    others = [c for c in grid.cells if c.column > 0 and c.row >= first and c.text]
    for attribute in ("bold", "shaded"):
        if others and all(getattr(c, attribute) is True for c in column) and not any(
            getattr(c, attribute) is True for c in others
        ):
            return True
    if grid.columns == 2 and len(row) == 2:
        left, right = ("".join(plain(c.text).split()) for c in row)
        if left in _KEY_LABELS and right not in _GENERIC_HEADERS:
            return True
    kind = data_pattern(row[0].text)
    if kind is None:
        return False
    below = [c for c in column if c.row > first]
    return bool(below) and sum(data_pattern(c.text) == kind for c in below) * 2 >= len(below)


def is_pair_table(grid: Grid, first: int = 0) -> bool:
    """'이름 | 값 | 이름 | 값' 처럼 한 행에 항목이 여러 쌍 놓인 머리글 없는 표인지."""
    if grid.columns < 4 or grid.columns % 2 or grid.hint_is_explicit:
        return False
    cells = [c for c in grid.cells if c.row >= first]
    if any(c.end_row - c.row > 1 or c.end_column - c.column > 1 or c.children for c in cells):
        return False
    top = {c.column: c.text for c in cells if c.row == first}
    names = [top.get(i, "") for i in range(0, grid.columns, 2)]
    values = [top.get(i, "") for i in range(1, grid.columns, 2)]
    # 첫 행의 이름 자리는 모두 글자이고, 값 자리에 데이터(ID·숫자·날짜·경로)가 있어야 한다.
    return all(names) and all(data_pattern(name) is None for name in names) and any(
        data_pattern(value) is not None or plain(value).startswith("/") for value in values
    )


def title_rows(grid: Grid, *, loose: bool = False) -> int:
    """표 맨 위의 '제목 한 칸' 행 수. loose(XLSX)는 병합하지 않고 값 하나만 있어도 제목으로 본다."""
    count = 0
    while grid.columns > 1 and count < grid.rows - 1:
        cells = _starting(grid, count)
        if len(cells) != 1 or cells[0].children or cells[0].end_row != count + 1:
            break
        full = cells[0].column == 0 and cells[0].end_column == grid.columns
        if not (full or (loose and cells[0].column == 0)):
            break
        if len(_starting(grid, count + 1)) < 2 and not full:
            break
        count += 1
    return count


def header_row_count(grid: Grid, first: int = 0) -> int:
    """first(제목 다음 행)부터 헤더가 몇 행인지."""
    available = grid.rows - first
    if available <= 0 or is_pair_table(grid, first):
        return 0
    if available == 1:
        if grid.header_hint == 0 or any(c.children for c in _starting(grid, first)):
            return 0
        return 1

    styled = max(_styled_rows(grid, "bold", first), _styled_rows(grid, "shaded", first))
    if grid.hint_is_explicit and grid.header_hint:
        count = max(grid.header_hint - first, 1)
    elif styled:
        count = styled
    elif _looks_headerless(grid, first):
        return 0
    elif grid.header_hint is not None:
        count = grid.header_hint
    else:
        count = 1
    if count <= 0:
        return 0

    # 병합 구조로 헤더 확장: 세로 병합은 끝까지, 가로 병합 아래의 하위 제목 행까지.
    while first + count < grid.rows:
        end = first + count
        header = [c for c in grid.cells if first <= c.row < end and c.text]
        reach = max((c.end_row for c in header), default=end)
        if end < reach < grid.rows:
            count = reach - first
            continue
        groups = [c for c in header if 1 < c.end_column - c.column < grid.columns]
        below = _starting(grid, end)
        if (
            end + 1 < grid.rows and below and groups
            and all(
                any(g.column <= c.column and c.end_column <= g.end_column and g.end_row == end for g in groups)
                and not c.children and data_pattern(c.text) is None
                for c in below
            )
            and any(len({c.text for c in below if g.column <= c.column < g.end_column}) >= 2 for g in groups)
        ):
            count += 1
            continue
        break
    return count if count < available else 1


def _aligned_numbered_items(rows: Collection[dict[int, GridCell]]) -> bool:
    """Both columns use the same ascending item numbers on each row."""
    previous = None
    for row in rows:
        if 0 not in row or 1 not in row:
            return False
        key = _NUMBERED_ITEM.match(plain(row[0].text).strip())
        value = _NUMBERED_ITEM.match(plain(row[1].text).strip())
        if not key or not value or key[1] != value[1] or len(key[2]) > 40:
            return False
        # Compare digit strings without converting arbitrary spreadsheet text to integers.
        digits = key[1].lstrip("0") or "0"
        number = (len(digits), digits)
        if previous is not None and number <= previous:
            return False
        previous = number
    return len(rows) >= 2


def _xlsx_headers(grid: Grid, first: int) -> tuple[int, bool, tuple[int, ...]] | None:
    """Return header row count, whether this is a key/value table, and matrix columns."""
    cells = [c for c in grid.cells if c.row >= first]
    if grid.hint_is_explicit or grid.header_hint is not None or is_pair_table(grid, first) or any(
        c.end_row != c.row + 1 or c.end_column != c.column + 1 or c.children for c in cells
    ):
        return None
    if grid.columns < 2 or grid.rows - first < 2:
        return None

    rows = defaultdict(dict)
    for cell in cells:
        if cell.text:
            rows[cell.row][cell.column] = cell
    top = rows.get(first, {})
    body = [row for number, row in rows.items() if number > first]
    left = [row[0] for row in rows.values() if 0 in row]
    interior = [c for row in body for col, c in row.items() if col > 0]
    if not top or not body or not interior:
        return 0, False, ()
    if grid.columns == 2 and _aligned_numbered_items([rows[number] for number in sorted(rows)]):
        return 0, True, ()

    # 헤더를 비교할 때 공백과 대소문자 차이를 없앤다.
    def name(cell):
        return "".join(plain(cell.text).casefold().split())

    # 짧고 숫자나 ID 같은 데이터 패턴이 아닌 셀을 헤더 후보로 본다.
    def label(cell):
        return len(plain(cell.text)) <= 40 and data_pattern(cell.text) is None

    # 가장자리 셀에만 공통 서식이 있는지 확인한다.
    # 본문 일부 행을 강조해도 머리글은 유지해야 하므로, 나머지 칸의 서식은 20%까지 허용한다.
    # shortcut: 임의로 잡은 비율, 머리글 판정이 흔들리는 문서가 나오면 조정한다.
    def styled(edge, rest):
        return bool(edge and rest) and any(
            all(getattr(c, attr) for c in edge) and sum(bool(getattr(c, attr)) for c in rest) * 5 <= len(rest)
            for attr in ("bold", "shaded")
        )

    top_cells = list(top.values())
    body_cells = [c for row in body for c in row.values()]
    top_score = 0
    if len(top) >= 2 and all(label(c) for c in top_cells):
        top_score += 3 * styled(top_cells, body_cells)
        top_score += 2 * (sum(name(c) in _XLSX_HEADERS for c in top_cells) * 2 >= len(top_cells))
        for col, heading in top.items():
            values = [row[col] for row in body if col in row]
            if values and len(values) * 2 >= len(body):
                kind = data_pattern(values[0].text)
                if (kind is not None and all(data_pattern(c.text) == kind for c in values)) or (
                    name(heading) in {"이메일", "email"} and all("@" in plain(c.text) for c in values)
                ):
                    top_score += 1

    row_labels = [row[0] for row in body if 0 in row]
    matrix_columns = []
    for col, heading in top.items():
        if col == 0 or not label(heading) or plain(heading.text).strip().upper() in _MATRIX_MARKS:
            continue
        marks = [plain(row[col].text).strip().upper() for row in body if col in row]
        if len(marks) >= 2 and len(marks) * 2 >= len(body) and set(marks) <= _MATRIX_MARKS:
            matrix_columns.append(col)
    if (
        len(matrix_columns) >= 2 and len(row_labels) == len(body)
        and all(plain(c.text).strip().upper() not in _MATRIX_MARKS for c in row_labels)
        and len({name(c) for c in row_labels}) == len(row_labels)
        and len({name(top[col]) for col in matrix_columns}) == len(matrix_columns)
    ):
        return 1, False, tuple(matrix_columns)

    left_score = 0
    if grid.columns == 2 and len(left) == len(body) + 1 and all(label(c) for c in left):  # noqa: SIM102 (조건 단계를 나눠 두는 편이 읽기 쉽다)
        if len({name(c) for c in left}) == len(left):
            right = [row[1] for row in rows.values() if 1 in row]
            if len(right) * 2 >= len(left):
                left_score += 3 * styled(left, right)
                if sum(name(c) in _KEY_LABELS for c in left) >= max(2, (len(left) + 1) // 2):
                    left_score += 4
                if len(left) >= 3 and sum(len(plain(c.text)) for c in right) * len(left) >= (
                    2 * sum(len(plain(c.text)) for c in left) * len(right)
                ):
                    left_score += 1

    if left_score >= 3 and left_score > top_score:
        return 0, True, ()
    if top_score >= 2 and top_score > left_score:
        return 1, False, ()
    return 0, False, ()


def first_row_columns(grid: Grid, row: int, *, fill_gaps: bool = False) -> tuple[tuple[int, int], ...]:
    """Use cell boundaries from the first table row only."""
    bounds = []
    cursor = 0
    for cell in sorted((cell for cell in grid.cells if cell.row == row), key=lambda cell: cell.column):
        if cell.end_column > cursor:
            if fill_gaps and bounds and cell.column > cursor:
                bounds[-1] = (bounds[-1][0], cell.column)
            bounds.append((max(cursor, cell.column), cell.end_column))
            cursor = cell.end_column
    return tuple(bounds)


def split_grouped_columns(
    grid: Grid, first: int, data_start: int, spans: tuple[tuple[int, int], ...], names: list[str],
) -> tuple[tuple[tuple[int, int], ...], list[str]]:
    """두 줄 헤더에서 가로 병합 칸 아래 하위 제목이 있으면 그 열을 하위 제목 단위로 나눈다.

    예: '일정'(F4:G4) 아래 '시작'·'종료' → 열 '일정 > 시작', '일정 > 종료'.
    첫 헤더 행 경계만 쓰면 하위 열 값이 한 칸에 줄바꿈으로 합쳐진다 (판정팀 B 테스트: WBS 일정, TC 수행 요약).
    잘못 쪼개지 않도록 병합 칸 바로 아래 행의 하위 제목이 병합 칸 너비를 빈틈없이 채우고,
    서로 다른 이름이 2개 이상이며, 데이터 모양(숫자·날짜·ID)이 아닐 때만 나눈다.
    """
    out_spans: list[tuple[int, int]] = []
    out_names: list[str] = []
    for (left, right), name in zip(spans, names, strict=True):
        group = next((c for c in grid.cells if c.row == first and c.column == left and c.text and not c.children
                      and 1 < c.end_column - c.column and c.end_column <= right and c.end_row < data_start), None)
        subs = sorted(
            (c for c in grid.cells if group and c.row == group.end_row and left <= c.column
             and c.end_column <= group.end_column and (c.text or c.children)),
            key=lambda c: c.column,
        )
        if (
            group is None or len(subs) < 2
            or subs[0].column != left or subs[-1].end_column != group.end_column
            or any(a.end_column != b.column for a, b in pairwise(subs))
            or any(c.children or data_pattern(c.text) is not None for c in subs)
            or len({plain(c.text).strip() for c in subs}) < 2
        ):
            out_spans.append((left, right))
            out_names.append(name)
            continue
        parent = " ".join(group.text.split())
        for index, sub in enumerate(subs):
            end = right if index == len(subs) - 1 else sub.end_column   # 빈 열을 메운 오른쪽 끝은 마지막 하위 열에
            out_spans.append((sub.column, end))
            out_names.append(f"{parent} > {' '.join(sub.text.split())}")
    return tuple(out_spans), out_names


# 셀이 걸치는 논리 열의 이름을 모은다.
def cell_labels(cell: TableCell, columns: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(columns[index] for index in cell.column_indexes)


# 셀 값을 행 번호와 논리 열 순서에 맞춰 배치한다.
def logical_rows(
    cells: list[TableCell], row_numbers: list[int], width: int,
) -> tuple[tuple[str | None, ...], ...]:
    values = {row: [[] for _ in range(width)] for row in row_numbers}
    for cell in cells:
        if cell.column_indexes and cell.value:
            values[cell.row][cell.column_indexes[0]].append(cell.value)
    return tuple(tuple("\n".join(parts) or None for parts in values[row]) for row in row_numbers)


def _split_row_line(
    group_cells: list[TableCell], first_row: int, last_row: int,
    columns: tuple[str, ...], references: Mapping[str, str],
) -> str | None:
    """한 행의 칸 하나만 위아래로 나뉜 경우 한 줄로 만든다.

    Word 등은 칸이 나뉘면 이웃 칸을 세로 병합으로 기록한다. 나뉜 열이 정확히 하나이고
    나머지 칸이 모두 그룹 전체를 가로지르면 병합이 아니라 '분리 셀'이 있는 한 행으로 본다.
    그렇지 않으면 None (행마다 따로 출력하는 기존 방식).
    """
    by_column: dict[int, list[TableCell]] = defaultdict(list)
    for cell in group_cells:
        if len(cell.column_indexes) == 1:
            by_column[cell.column_indexes[0]].append(cell)
    split_columns = [
        index for index, cells in by_column.items()
        if len(cells) > 1 and len({cell.row for cell in cells}) > 1
    ]
    if len(split_columns) != 1:
        return None
    split_cells = sorted(by_column[split_columns[0]], key=lambda cell: cell.row)
    others = [cell for cell in group_cells if cell not in split_cells]
    if any(cell.row != first_row or cell.end_row != last_row for cell in others):
        return None

    marker = "[분리 셀]"
    if all(upper.end_row < lower.row for upper, lower in pairwise(split_cells)):
        marker = "[행 방향 분할·위→아래]"
    pairs = []
    for cell in sorted(group_cells, key=lambda cell: (min(cell.column_indexes, default=0), cell.row)):
        if cell in split_cells:
            if cell is not split_cells[0]:
                continue
            parts = [
                " ".join(filter(None, (part.value, references.get(part.range)))) or "[빈 셀]"
                for part in split_cells
            ]
            pairs.append(f"{columns[split_columns[0]]}: {marker} {' / '.join(parts)}")
            continue
        reference = references.get(cell.range)
        value = " ".join(filter(None, (cell.value, reference)))
        if not value:
            continue
        label = " + ".join(cell_labels(cell, columns)) or f"첫 행 범위 밖 ({cell.range})"
        if reference and cell.column_indexes:
            label = f"{label} ({cell.range})"
        pairs.append(f"{label}: {value}")
    return "  |  ".join(pairs)


# 병합된 행을 묶고 표의 데이터 행을 블록으로 변환한다.
def table_row_blocks(
    cells: list[TableCell],
    columns: tuple[str, ...],
    location: Location,
    heading_path: tuple[str, ...],
    *,
    row_numbers: list[int],
    column_spans: tuple[tuple[int, int], ...],
    keep_rows: Collection[int] = (),
    references: Mapping[str, str] | None = None,
) -> list[Block]:
    references = references or {}
    by_row: dict[int, list[TableCell]] = defaultdict(list)
    for cell in cells:
        by_row[cell.row].append(cell)

    blocks = []
    start = 0
    while start < len(row_numbers):
        end = start
        last_row = row_numbers[start]
        lines = []
        merged = []
        group_cells = []
        spanning = []
        while end < len(row_numbers) and row_numbers[end] <= last_row:
            row = row_numbers[end]
            active = by_row[row]
            group_cells.extend(active)
            split = defaultdict(list)
            for cell in active:
                if len(cell.column_indexes) == 1:
                    split[cell.column_indexes[0]].append(cell)
            pairs = []
            rendered = set()
            spanning = [cell for cell in spanning if cell.end_row >= row]
            display_cells = sorted(
                [*active, *spanning],
                key=lambda cell: min(cell.column_indexes, default=len(columns)),
            ) if spanning else active
            for cell in display_cells:
                labels = cell_labels(cell, columns)
                label = " + ".join(labels) or f"첫 행 범위 밖 ({cell.range})"
                if cell.row < row:
                    pairs.append(f"{label}: [병합 셀 {cell.range} 참조]")
                    continue
                last_row = max(last_row, cell.end_row)
                if cell.end_row > row:
                    spanning.append(cell)
                if ":" in cell.range:
                    merged.append(cell.range)
                reference = references.get(cell.range)
                index = cell.column_indexes[0] if len(cell.column_indexes) == 1 else None
                if index is not None and len(split[index]) > 1:
                    if index in rendered:
                        continue
                    rendered.add(index)
                    parts = []
                    for part in split[index]:
                        value = part.value
                        if child := references.get(part.range):
                            value = " ".join(filter(None, (value, child)))
                        parts.append(value or "[빈 셀]")
                    marker = (
                        "[열 방향 분할·왼쪽→오른쪽]"
                        if all(part.end_row == cell.end_row for part in split[index])
                        else "[분리 셀]"
                    )
                    pairs.append(f"{columns[index]}: {marker} {' / '.join(parts)}")
                    continue
                value = " ".join(filter(None, (cell.value, reference)))
                if not value and cell.end_row == row:
                    continue
                if len(labels) > 1 or cell.row != cell.end_row:
                    label = f"{label} (병합 셀 {cell.range})"
                elif reference and labels:
                    span = f"병합 셀 {cell.range}" if ":" in cell.range else cell.range
                    label = f"{label} ({span})"
                pairs.append(f"{label}: {value or '[빈 셀]'}")
            if pairs:
                lines.append("  |  ".join(pairs))
            end += 1

        grouped = end > start + 1
        split_line = (
            _split_row_line(group_cells, row_numbers[start], last_row, columns, references) if grouped else None
        )
        if split_line:
            lines = [split_line]
        if lines or merged or row_numbers[start] in keep_rows:
            first_row = row_numbers[start]
            row_location = (
                replace(location, row=first_row, end_row=last_row if grouped else None)
                if location.sheet is not None else
                replace(location, table_row=first_row, table_end_row=last_row if grouped else None)
            )
            blocks.append(Block(
                BlockKind.TABLE_ROW_GROUP if grouped and not split_line else BlockKind.TABLE_ROW,
                row_location, "\n".join(f"- {line}" if grouped and not split_line else line for line in lines),
                heading_path=heading_path,
                context=", ".join(columns), table_columns=columns,
                table_rows=logical_rows(group_cells, row_numbers[start:end], len(columns)),
                table_cells=tuple(group_cells),
                table_column_spans=column_spans,
            ))
        start = end
    return blocks


def _table_columns(
    grid: Grid, *, sheet: bool, prefix: str, loose_title: bool,
    inherited_columns: tuple[str, ...], inherited_spans: tuple[tuple[int, int], ...],
):
    """Resolve title/header rows and logical column names before projecting cells."""
    key_value = False
    matrix_columns = ()
    if inherited_columns:
        titles, count = 0, 0
        columns, column_spans = inherited_columns, inherited_spans or first_row_columns(grid, 0)
    else:
        titles = title_rows(grid, loose=loose_title)
        inferred = _xlsx_headers(grid, titles) if sheet else None
        if grid.hint_is_explicit:
            titles = 0
            count = min(grid.rows, grid.header_hint or 0)
        elif inferred is not None:
            count, key_value, matrix_columns = inferred
        else:
            count = header_row_count(grid, titles)
        column_spans = (
            tuple((col, col + 1) for col in range(grid.columns))
            if inferred is not None and (not count or matrix_columns)
            else first_row_columns(grid, titles, fill_gaps=bool(count))
        )
        labels = {c.column: " ".join(c.text.split()) for c in grid.cells if c.row == titles and c.text}
        names = [labels.get(left, f"{prefix}{index}") if count else f"{prefix}{index}"
                 for index, (left, _) in enumerate(column_spans, start=1)]
        if count > 1:
            column_spans, names = split_grouped_columns(grid, titles, titles + count, column_spans, names)
        duplicates = Counter(names)
        seen = Counter()
        taken = {name for name in names if duplicates[name] == 1}   # 번호를 붙일 때 피할 원래 이름
        columns = []
        for name in names:
            if duplicates[name] == 1:
                columns.append(name)
                continue
            seen[name] += 1
            while f"{name}({seen[name]})" in taken:
                seen[name] += 1
            columns.append(f"{name}({seen[name]})")
        columns = tuple(columns)
    return titles, count, columns, column_spans, key_value, matrix_columns


def structured_blocks(
    grid: Grid,
    location: Location,
    heading_path: tuple[str, ...],
    next_index: Callable[[], int | None],
    *,
    prefix: str = "열",
    loose_title: bool = False,
    row_numbers: list[int] | None = None,
    column_numbers: list[int] | None = None,
    inherited_columns: tuple[str, ...] = (),
    inherited_spans: tuple[tuple[int, int], ...] = (),
) -> list[Block]:
    """Grid 하나(와 그 안의 표)를 읽기 순서의 Block 목록으로 만든다.

    row_numbers / column_numbers는 XLSX 원본 좌표나 이어지는 표의 행 순번에 쓴다.
    inherited_columns가 있으면 앞 페이지나 슬라이드 표의 열 이름과 인덱스를 이어받는다.
    """
    sheet = location.sheet is not None
    row_numbers = row_numbers or list(range(1, grid.rows + 1))
    column_numbers = column_numbers or list(range(1, grid.columns + 1))
    if location.index is None or location.parent_table_index is not None or (not sheet and not inherited_columns):
        location = replace(location, index=next_index())

    titles, count, columns, column_spans, key_value, matrix_columns = _table_columns(
        grid, sheet=sheet, prefix=prefix, loose_title=loose_title,
        inherited_columns=inherited_columns, inherited_spans=inherited_spans,
    )
    data_start = titles + count
    names_only = [plain(name) for name in columns]
    matrix_label = names_only.index("기능") if matrix_columns and "기능" in names_only else 0
    matrix_has_corner = bool(matrix_columns) and any(
        c.row == titles and c.column == 0 and c.text for c in grid.cells
    )
    references: dict[str, str] = {}

    # 엑셀에서는 시트 행 번호를 붙이고 다른 형식에서는 표 위치를 그대로 사용한다.
    def at(row: int) -> Location:
        return replace(location, row=row_numbers[row]) if sheet else location

    # 분리 셀 행이 흡수한 행 번호. 칸 주소(A9 등)도 table_row와 같은 번호 체계를 쓰도록 당긴다.
    absorbed: set[int] = set()

    # 분할 셀이 흡수한 앞쪽 행 수만큼 출력용 행 번호를 당긴다.
    def shifted(row: int) -> int:
        return row - sum(1 for number in absorbed if number < row)

    # 격자 좌표를 출력에 쓰는 A1 형식의 셀 주소로 바꾼다.
    def cell_address(row: int, column: int) -> str:
        return f"{get_column_letter(column_numbers[column])}{shifted(row_numbers[row])}"

    # 셀 안의 중첩 표를 읽어 블록으로 변환하고 참조를 기록한다.
    def children_of(cells) -> list[Block]:
        found = []
        for cell in sorted(cells, key=lambda c: (c.row, c.column)):
            for child in cell.children:
                child_location = replace(
                    location,
                    parent_table_index=location.index,
                    parent_table_cell=cell_address(cell.row, cell.column),
                    parent_table_cell_end=cell_address(cell.end_row - 1, cell.end_column - 1),
                    table_row=None, table_end_row=None, row=None, end_row=None,
                )
                child_blocks = structured_blocks(child, child_location, heading_path, next_index, prefix=prefix)
                if child_blocks and (index := child_blocks[0].location.index) is not None:
                    key = projected_cell(cell).range
                    reference = f"[중첩 표 {index + 1} 참조]"
                    references[key] = " ".join(filter(None, (references.get(key), reference)))
                found.extend(child_blocks)
        return found

    # 격자 셀을 주소, 논리 열 번호, 값이 들어 있는 TableCell로 바꾼다.
    def projected_cell(cell: GridCell) -> TableCell:
        first = cell_address(cell.row, cell.column)
        last = cell_address(cell.end_row - 1, cell.end_column - 1)
        indexes = tuple(index for index, (left, right) in enumerate(column_spans)
                        if left < cell.end_column and cell.column < right)
        return TableCell(
            row_numbers[cell.row], row_numbers[cell.end_row - 1],
            first if first == last else f"{first}:{last}", indexes, cell.text,
        )

    # 격자 셀을 행과 열 순서로 정렬한 다음 TableCell로 변환한다.
    def project(cells):
        return [projected_cell(cell) for cell in sorted(cells, key=lambda cell: (cell.row, cell.column))]

    blocks: list[Block] = []
    shared = {
        "heading_path": heading_path, "table_columns": columns, "table_column_spans": column_spans,
    }
    if grid.title:
        blocks.append(Block(BlockKind.TABLE_TITLE, at(0), grid.title, **shared))
    for row in range(titles):
        cell = _starting(grid, row)[0]
        title_location = at(row)
        if not sheet:
            title_location = replace(title_location, table_row=row + 1)
        title_cell = projected_cell(cell)
        details = {
            "table_rows": logical_rows([title_cell], [row_numbers[row]], len(columns)),
            "table_cells": (title_cell,),
        }
        blocks.append(Block(BlockKind.TABLE_TITLE, title_location, cell.text, **shared, **details))

    if count:
        header_cells = [c for c in grid.cells if titles <= c.row < data_start]
        header_location = at(titles)
        if not sheet:
            header_location = replace(
                location, table_row=titles + 1, table_end_row=data_start if count > 1 else None,
            )
        header_data = project(header_cells)
        header_rows = logical_rows(header_data, row_numbers[titles:data_start], len(columns))
        header_text = "  |  ".join(columns)
        for row in header_rows[1:]:
            # 열 이름에 이미 들어간 하위 제목('일정 > 시작'의 '시작')은 다시 적지 않는다
            parts = [
                f"{name}: {' / '.join(value.splitlines())}" for name, value in zip(columns, row)
                if value and not name.endswith(f" > {' '.join(value.split())}")
            ]
            if parts:
                header_text += "\n" + "  |  ".join(parts)
        for cell in header_data:
            if not cell.column_indexes and cell.value:
                header_text += f"\n첫 행 범위 밖 ({cell.range}): {cell.value}"
        children = children_of(header_cells)
        if sheet and count > 1:
            header_location = replace(header_location, end_row=row_numbers[data_start - 1])
        reference_header = None
        if references:
            by_column = {}
            for cell in header_data:
                if cell.range not in references:
                    continue
                label = " + ".join(cell_labels(cell, columns))
                index = cell.column_indexes[0] if cell.column_indexes else len(columns)
                by_column.setdefault(index, []).append(f"{label} ({cell.range}): {references[cell.range]}")
            reference_header = "  |  ".join(
                part for index, name in enumerate((*columns, ""))
                for part in by_column.get(index, [name]) if part
            )
            if "\n" in header_text:
                reference_header += "\n" + header_text.split("\n", 1)[1]
            references.clear()
        blocks.append(Block(
            BlockKind.TABLE_HEADER, header_location, header_text,
            table_rows=header_rows, table_cells=tuple(header_data),
            table_reference_text=reference_header, **shared,
        ))
        blocks.extend(children)

    data_cells = [cell for cell in grid.cells if cell.row >= data_start]
    projected = project(data_cells)
    nested = [cell for cell in data_cells if cell.children]
    numbers = row_numbers[data_start:]
    pairs = not inherited_columns and is_pair_table(grid, titles)

    # 표의 데이터 행을 블록으로 바꾸고 필요할 때 중첩 표 참조를 넣는다.
    def row_blocks(refs=None):
        return table_row_blocks(
            projected, columns, location, heading_path,
            row_numbers=numbers, column_spans=column_spans,
            keep_rows=numbers,
            references=refs,
        )

    source_cells = {}
    if not sheet:
        # 먼저 한 번 돌려 분리 셀 행이 흡수하는 행을 찾고, 칸 주소를 그에 맞춰 다시 만든다.
        for probe in row_blocks():
            top, bottom = probe.location.table_row, probe.location.table_end_row
            if probe.kind == BlockKind.TABLE_ROW and bottom and bottom > top:
                absorbed.update(range(top + 1, bottom + 1))
        if absorbed:
            original = projected
            projected = project(data_cells)
            source_cells = dict(zip(projected, original, strict=True))

    display_positions = {}
    shift = 0  # 분리 셀 행이 흡수한 원본 행 수만큼 뒤 행 번호를 당긴다 (번호에 빈 칸이 없도록)
    for block in row_blocks():
        first = block.location.row if sheet else block.location.table_row
        last = (block.location.end_row if sheet else block.location.table_end_row) or first
        key = block.location
        is_split_row = block.kind == BlockKind.TABLE_ROW and last > first
        if pairs:
            row = block.table_rows[0]
            text = "  |  ".join(
                f"{name or ''}: {value or ''}" for name, value in zip(row[::2], row[1::2]) if name or value
            )
            block = replace(block, text=text)
        elif key_value:
            label, value = block.table_rows[0]
            if label and value is not None:
                block = replace(block, text=f"{label}: {value}")
        elif matrix_columns:
            row = block.table_rows[0]
            label = row[matrix_label] or row[0]
            if label:
                text = "  |  ".join(
                    f"{label} / {column}: {value}" if col in matrix_columns else f"{column}: {value}"
                    for col, (column, value) in enumerate(zip(columns, row))
                    if value is not None and (col != 0 or matrix_has_corner)
                )
                block = replace(block, text=text)
        inside = [cell for cell in nested if first <= row_numbers[cell.row] <= last]
        if inside:
            display_positions[key] = len(blocks)
            block = replace(block, kind=BlockKind.TABLE_ROW_GROUP)
        if is_split_row or shift:
            # 분리 셀 행은 한 행이므로 범위를 지운다. docx·pptx·pdf는 뒤 행 번호도 당긴다.
            # xlsx의 row는 실제 시트 행 번호라서 당기지 않는다.
            loc = block.location
            if sheet:
                loc = replace(loc, end_row=None if is_split_row else loc.end_row)
            else:
                end = None if is_split_row or loc.table_end_row is None else loc.table_end_row - shift
                loc = replace(loc, table_row=loc.table_row - shift, table_end_row=end)
            block = replace(block, location=loc)
        if is_split_row and not sheet:
            shift += last - first
        if source_cells:
            block = replace(block, table_cells=tuple(source_cells[cell] for cell in block.table_cells))
        blocks.append(block)
        blocks.extend(children_of(inside))
    if references:
        for display in row_blocks(references):
            if (position := display_positions.get(display.location)) is not None:
                blocks[position] = replace(blocks[position], table_reference_text=display.text)
    return blocks


# 표 제목과 셀 텍스트를 모으고 중첩 표의 텍스트도 포함한다.
def grid_texts(grid: Grid) -> list[str]:
    texts = [grid.title]
    for cell in grid.cells:
        texts.append(cell.text)
        for child in cell.children:
            texts.extend(grid_texts(child))
    return [text for text in texts if text]


@dataclass
class _Previous:
    """페이지나 슬라이드를 넘어 이어지는 표의 직전 조각 정보."""
    page: int
    end: int                        # 이 표를 낸 직후의 블록 수
    box: tuple[float, float, float, float]
    columns: tuple[str, ...]
    column_spans: tuple[tuple[int, int], ...]
    grid_width: int
    header_styled: bool
    first_value_pattern: int | None
    index: int
    last_row: int
    heading: tuple[str, ...]
    header_labels: tuple[str, ...]
    column_ranges: tuple[tuple[float, float], ...] | None = None  # PDF 열마다 칸(글자)이 차지한 가로 구간


def column_ranges(grid: Grid) -> tuple[tuple[float, float], ...] | None:
    """열마다 한 칸짜리 셀 상자의 가로 구간을 합친 것. 좌표가 없는 열이 있으면 None."""
    ranges: list[tuple[float, float] | None] = [None] * grid.columns
    for cell in grid.cells:
        if cell.box is None or cell.end_column - cell.column != 1 or not cell.text:
            continue
        left, right = float(cell.box[0]), float(cell.box[2])
        old = ranges[cell.column]
        ranges[cell.column] = (left, right) if old is None else (min(old[0], left), max(old[1], right))
    if any(r is None for r in ranges):
        return None
    return tuple(ranges)  # type: ignore[arg-type]


def _columns_line_up(upper, lower) -> bool:
    """두 표 조각의 열이 같은 가로 위치에 있는지. 한쪽은 글자 상자, 다른 쪽은 칸 경계일 수 있어
    좁은 쪽 폭의 대부분이 같은 열의 넓은 쪽과 겹치면 같은 열로 본다."""
    if not upper or not lower or len(upper) != len(lower) or len(upper) < 2:
        return False
    for (a0, a1), (b0, b1) in zip(upper, lower, strict=True):
        overlap = min(a1, b1) - max(a0, b0)
        if overlap < 0.6 * max(min(a1 - a0, b1 - b0), 1.0):
            return False
    return True


# 첫 행의 내용이 있는 셀이 모두 굵거나 모두 배경색을 가지는지 확인한다.
def _styled_first_row(grid: Grid) -> bool:
    cells = [c for c in grid.cells if c.row == 0 and c.text]
    return bool(cells) and (all(c.bold for c in cells) or all(c.shaded for c in cells))


def _same_width(box, previous, leftover: bool) -> bool:
    """좌우 끝이 앞 표와 맞는지 본다. 넘어온 한 줄은 앞 표 상자가 삐져나온 글자만큼 넓을 수 있다."""
    if abs(box[0] - previous[0]) > 8:
        return False
    if abs(box[2] - previous[2]) <= 8:
        return True
    return leftover and box[2] <= previous[2] and box[2] - box[0] >= 0.85 * (previous[2] - previous[0])


def _continuation_header_rows(previous: _Previous | None, page: int, box, grid: Grid, end: int, *, slide: bool) -> int | None:
    """이어지는 표라면 생략할 반복 헤더 행 수를 반환한다."""
    if (
        previous is None or page != previous.page + 1 or end != previous.end
        or grid.columns != previous.grid_width or grid.title
    ):
        return None
    # PDF: 왼쪽 끝과 안쪽 열 경계가 맞으면 오른쪽 끝은 달라도 된다.
    # 앞 쪽 표 상자가 삐져나온 글자만큼 오른쪽으로 넓게 잡히는 경우가 있다 (쪽 나눔 위치만 바뀐 PDF가 다른 표로 읽히던 문제)
    lined_up = (
        not slide and box is not None and previous.box is not None
        and abs(box[0] - previous.box[0]) <= 8
        and _columns_line_up(previous.column_ranges, column_ranges(grid))
    )
    if not lined_up and not _same_width(box, previous.box, not slide and grid.rows == 1 and grid.header_hint == 0):
        return None
    first = sorted((c for c in grid.cells if c.row == 0 and c.text), key=lambda c: c.column)
    labels = tuple(" ".join(plain(c.text).split()).casefold() for c in first)
    if labels and labels == previous.header_labels:
        if all(c.end_row == 1 and not c.children for c in grid.cells if c.row == 0):
            return 1
        return None
    if not first or _styled_first_row(grid) or title_rows(grid):
        return None
    # PDF: 바로 다음 쪽 맨 앞에서 열 수·왼쪽 끝·안쪽 열 경계가 같으면 같은 표가 넘어온 것이다.
    # (머리글 서식이나 첫 칸 값 패턴 같은 단서가 없는 표도 이어 붙인다)
    if lined_up:
        return 0
    same_kind = (
        previous.first_value_pattern is not None
        and data_pattern(first[0].text) == previous.first_value_pattern
    )
    if slide:
        return 0 if not grid.header_hint and same_kind else None
    if previous.header_styled or same_kind or grid.header_hint == 0:
        return 0
    return None


def _paged_table_blocks(grid, location, box, heading, next_index, previous, blocks):
    """표 조각을 변환하고 다음 페이지나 슬라이드에 이어갈 위치를 저장한다."""
    end = len(blocks)
    slide = location.slide is not None
    page = location.slide if slide else location.page
    if slide and (
        previous is None or heading != previous.heading or box is None or previous.box is None
    ):
        previous = None
    adjacent_end = end
    if slide and heading and blocks and blocks[-1].kind == BlockKind.HEADING and blocks[-1].location.slide == page:
        adjacent_end -= 1
    repeat = _continuation_header_rows(previous, page, box, grid, adjacent_end, slide=slide)
    continued = repeat is not None
    if repeat:
        grid = replace(grid, rows=grid.rows - repeat, cells=[
            replace(cell, row=cell.row - repeat, end_row=cell.end_row - repeat)
            for cell in grid.cells if cell.row >= repeat
        ])
    index = previous.index if continued else None
    offset = previous.last_row if continued else 0
    if not grid.rows:
        return [], replace(previous, page=page, box=box, end=end) if continued else previous
    blocks = structured_blocks(
        grid, replace(location, index=index), heading, next_index,
        inherited_columns=previous.columns if continued else (),
        inherited_spans=previous.column_spans if continued else (),
        row_numbers=list(range(offset + 1, offset + grid.rows + 1)) if continued else None,
    )
    if not blocks:
        return blocks, previous
    root = blocks[0].location.index
    last_row = max(
        (block.location.table_end_row or block.location.table_row or offset
         for block in blocks if block.location.index == root),
        default=offset,
    )
    data_start = 0
    if not continued:
        titles = title_rows(grid)
        data_start = titles + header_row_count(grid, titles)
    first_data = next(
        (c.text for c in grid.cells if c.column == 0 and c.row >= data_start and c.text), "",
    )
    header_labels = previous.header_labels if continued else ()
    if not continued and data_start > titles:
        header_labels = tuple(
            " ".join(plain(cell.text).split()).casefold()
            for cell in sorted(grid.cells, key=lambda cell: cell.column)
            if cell.row == titles and cell.text
        )
    return blocks, _Previous(
        page, end + len(blocks), box, blocks[0].table_columns, blocks[0].table_column_spans,
        grid.columns, previous.header_styled if continued else _styled_first_row(grid),
        data_pattern(first_data), root, last_row, heading, header_labels,
        None if slide else column_ranges(grid),
    )
