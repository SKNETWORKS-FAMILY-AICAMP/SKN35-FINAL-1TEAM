"""PowerPoint 표를 원본에서 직접 읽고, 칸 위에 겹쳐 놓은 표를 중첩 표로 묶는다."""

from functools import lru_cache
from itertools import accumulate

from lxml import etree
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn

from .table_grid import (
    Grid,
    GridCell,
    adjust_lightness,
    is_red,
    rich_text,
    theme_colors,
)


@lru_cache(maxsize=8)
def _theme(part) -> tuple[dict[str, str], dict[str, str]]:
    """슬라이드 마스터의 (테마 색상표, tx1·bg1 같은 이름의 연결표)."""
    mapping = part._element.find(qn("p:clrMap"))
    xml = part.part_related_by(RT.THEME).blob
    return theme_colors(xml), {} if mapping is None else dict(mapping.attrib)


def _color(fill, paragraph) -> str | None:
    """단색 채우기의 RGB. 직접 지정한 값과 테마 색(밝기 조정 포함)을 읽는다."""
    if (color := fill.find(qn("a:srgbClr"))) is not None:
        value = color.get("val")
    elif (color := fill.find(qn("a:schemeClr"))) is not None:
        layout = paragraph.part.slide_layout
        palette, mapping = _theme(layout.slide_master.part)
        # 슬라이드나 레이아웃이 색 연결을 바꾼 경우 그 값을 우선한다.
        for part in (paragraph.part, layout):
            override = part._element.find(f"{qn('p:clrMapOvr')}/{qn('a:overrideClrMapping')}")
            if override is not None:
                mapping = dict(override.attrib)
                break
        name = color.get("val")
        value = palette.get(mapping.get(name, name))
    else:
        return None
    if value is None:
        return None
    for change in color:
        amount = int(change.get("val", 0)) / 100000
        if change.tag in (qn("a:lumMod"), qn("a:shade")):
            value = adjust_lightness(value, scale=amount)
        elif change.tag == qn("a:lumOff"):
            value = adjust_lightness(value, offset=amount)
        elif change.tag == qn("a:tint"):
            value = adjust_lightness(value, scale=amount, offset=1 - amount)
    return value


def _inherited(paragraph) -> list:
    """글자에 지정이 없을 때 서식을 물려주는 요소들을 가까운 순서로 반환한다.

    도형 목록 스타일 → 레이아웃 개체 틀 → 마스터 개체 틀 → 마스터 글자 스타일 (또는 도형 스타일).
    """
    properties = paragraph._p.find(qn("a:pPr"))
    depth = 0 if properties is None else int(properties.get("lvl", 0))
    level = f"{qn(f'a:lvl{depth + 1}pPr')}/{qn('a:defRPr')}"
    found = [None if properties is None else properties.find(qn("a:defRPr"))]
    shape = next(paragraph._p.iterancestors(qn("p:sp")), None)
    if shape is None:       # 표 칸
        return [node for node in found if node is not None]

    # 요소의 목록 스타일에서 현재 문단 단계의 기본 글자 서식을 찾는다.
    def listed(element):
        return element.find(f"{qn('p:txBody')}/{qn('a:lstStyle')}/{level}")

    found.append(listed(shape))
    defaults = paragraph.part.package.presentation_part.presentation._element
    holder = shape.find(f"{qn('p:nvSpPr')}/{qn('p:nvPr')}/{qn('p:ph')}")
    if holder is None:
        found.append(shape.find(f"{qn('p:style')}/{qn('a:fontRef')}"))
        found.append(defaults.find(f"{qn('p:defaultTextStyle')}/{level}"))
    else:
        layout = paragraph.part.slide_layout
        index = int(holder.get("idx", 0))
        base = next((p for p in layout.placeholders if p.placeholder_format.idx == index), None)
        kind = holder.get("type")
        if base is not None:
            found.append(listed(base._element))
            kind = kind or base._element.find(f".//{qn('p:ph')}").get("type")
        kind = {"ctrTitle": "title", "title": "title", "dt": "dt", "ftr": "ftr", "sldNum": "sldNum"}.get(kind, "body")
        master = layout.slide_master
        found.extend(
            listed(p._element) for p in master.placeholders
            if p._element.find(f".//{qn('p:ph')}").get("type", "body") == kind
        )
        style = {"title": "titleStyle", "body": "bodyStyle"}.get(kind, "otherStyle")
        found.append(master._element.find(f"{qn('p:txStyles')}/{qn(f'p:{style}')}/{level}"))
    return [node for node in found if node is not None]


def _table_styles(part) -> dict[str, object]:
    """ppt/tableStyles.xml의 {스타일 ID: 요소}. 문서에서 쓴 표 스타일의 정의가 들어 있다."""
    for relation in part.package.presentation_part.rels.values():
        if relation.reltype == RT.TABLE_STYLES and not relation.is_external:
            root = etree.fromstring(relation.target_part.blob, etree.XMLParser(resolve_entities=False))
            return {style.get("styleId"): style for style in root.iterchildren(qn("a:tblStyle"))}
    return {}


def _cell_style(table, style, row: int, column: int):
    """표 스타일에서 이 칸의 글자색을 정하는 요소. 우선순위가 높은 부분부터 본다."""
    flags = table._tbl.find(qn("a:tblPr"))

    # 표에서 해당 스타일 옵션(첫 행, 줄무늬 등)이 켜졌는지 확인한다.
    def on(name):
        return flags is not None and flags.get(name) in ("1", "true")

    last_row, last_column = len(table.rows) - 1, len(table.columns) - 1
    first = on("firstRow")
    parts = [
        ("firstRow", first and row == 0), ("lastRow", on("lastRow") and row == last_row),
        ("firstCol", on("firstCol") and column == 0), ("lastCol", on("lastCol") and column == last_column),
        ("band1H", on("bandRow") and (row - first) % 2 == 0), ("band2H", on("bandRow") and (row - first) % 2 == 1),
        ("band1V", on("bandCol") and (column - on("firstCol")) % 2 == 0),
        ("band2V", on("bandCol") and (column - on("firstCol")) % 2 == 1), ("wholeTbl", True),
    ]
    for name, applies in parts:
        text = style.find(f"{qn(f'a:{name}')}/{qn('a:tcTxStyle')}") if applies else None
        if text is None:
            continue
        # 색은 tcTxStyle 바로 아래 또는 fontRef 아래에 있다.
        for node in (text, text.find(qn("a:fontRef"))):
            if node is not None and any(node.find(qn(tag)) is not None for tag in ("a:srgbClr", "a:schemeClr")):
                return node
    return None


def slide_text(paragraph, extra=None) -> str:
    """문단 글자에 빨간 글자·취소선 표시를 단다.

    shortcut: 표 스타일과 프레젠테이션 기본 글자 스타일은 보지 않는다. 그 색으로 변경 표시를 하면 추가할 것.
    """
    inherited = None
    parts = []
    for child in paragraph._p:
        if child.tag == qn("a:br"):
            parts.append((False, False, "\n"))
        if child.tag not in (qn("a:r"), qn("a:fld")):
            continue
        inherited = _inherited(paragraph) if inherited is None else inherited
        run = child.find(qn("a:rPr"))
        own = [*([] if run is None else [run]), *inherited, *([] if extra is None else [extra])]
        strike = next((node.get("strike") for node in own if node.get("strike")), None)
        # 도형 스타일(fontRef)과 표 스타일은 색 요소를 바로 아래에 둔다.
        direct = (qn("a:fontRef"), qn("a:tcTxStyle"))
        fill = next((
            f for node in own
            if (f := node if node.tag in direct else node.find(qn("a:solidFill"))) is not None
        ), None)
        color = None if fill is None else _color(fill, paragraph)
        parts.append((
            strike in ("sngStrike", "dblStrike"), is_red(color),
            (child.findtext(qn("a:t")) or "").replace("\v", "\n"),
        ))
    return rich_text(parts)


# 슬라이드 표 셀에서 텍스트와 굵은 글자 정보를 읽는다.
def _cell(cell, row: int, column: int, style=None) -> GridCell:
    total = bold = 0
    lines = []
    for paragraph in cell.text_frame.paragraphs:
        lines.append(slide_text(paragraph, style).strip())
        for run in paragraph.runs:
            length = len(run.text.strip())
            value = run.font.bold if run.font.bold is not None else paragraph.font.bold
            total += length
            bold += length if value else 0
    properties = cell._tc.find(qn("a:tcPr"))
    shaded = False
    if properties is not None:
        fill = properties.find(qn("a:solidFill"))
        if fill is not None:
            color = fill.find(qn("a:srgbClr"))
            shaded = color is None or color.get("val", "").upper() != "FFFFFF"
        shaded = shaded or properties.find(qn("a:gradFill")) is not None
    return GridCell(
        row, column, row + cell.span_height, column + cell.span_width,
        "\n".join(filter(None, lines)), bold == total if total else None, shaded,
    )


# 슬라이드 표 도형을 Grid와 칸 경계 좌표로 바꾼다.
def read_slide_table(shape) -> tuple[Grid, dict]:
    table = shape.table
    identifier = table._tbl.findtext(f"{qn('a:tblPr')}/{qn('a:tableStyleId')}")
    style = _table_styles(shape.part).get(identifier) if identifier else None
    cells = [
        _cell(cell, r, c, None if style is None else _cell_style(table, style, r, c))
        for r, row in enumerate(table.rows)
        for c, cell in enumerate(row.cells) if not cell.is_spanned
    ]
    grid = Grid(
        len(table.rows), len(table.columns), cells,
        header_hint=1 if table.first_row else None,
    )
    geometry = {}
    if None not in (shape.left, shape.top, shape.width, shape.height):
        parent = shape._element.getparent()
        geometry = {
            "x": list(accumulate((column.width for column in table.columns), initial=shape.left)),
            "y": list(accumulate((row.height for row in table.rows), initial=shape.top)),
            "box": [shape.left, shape.top, shape.left + shape.width, shape.top + shape.height],
            # 그룹 안 좌표는 그룹마다 기준이 다르므로 같은 부모끼리만 겹침을 비교한다.
            "space": parent.getroottree().getpath(parent),
        }
    return grid, geometry


def nest_overlapping(tables: dict[str, tuple[int, Grid, dict]]) -> set[str]:
    """{ref: (슬라이드, Grid, 좌표)}에서 칸 안에 완전히 들어간 표를 그 칸의 자식으로 옮긴다.

    자식이 된 표의 ref를 돌려준다.
    """
    nested = set()
    for ref, (slide, grid, geometry) in tables.items():
        if not geometry:
            continue
        left, top, right, bottom = geometry["box"]
        child_area = (right - left) * (bottom - top)
        if child_area <= 0:
            continue
        containers = []
        for other, (other_slide, parent, frame) in tables.items():
            if other == ref or other_slide != slide or not frame or frame["space"] != geometry["space"]:
                continue
            x, y = frame["x"], frame["y"]
            for cell in parent.cells:
                x0, x1 = x[cell.column], x[cell.end_column]
                y0, y1 = y[cell.row], y[cell.end_row]
                area = (x1 - x0) * (y1 - y0)
                if x0 <= left < right <= x1 and y0 <= top < bottom <= y1 and child_area < area:
                    containers.append((area, other, cell))
        containers.sort(key=lambda item: item[0])
        if containers and (len(containers) == 1 or containers[0][0] < containers[1][0]):
            containers[0][2].children.append(grid)
            nested.add(ref)
    return nested
