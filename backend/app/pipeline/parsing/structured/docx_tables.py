"""Word 표를 원본 XML에서 직접 읽는다 (병합·중첩·서식 보존).
"""


from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from .base import ParseError
from .table_grid import Grid, GridCell, is_caption, is_red, plain, rich_text

_MAX_COLUMNS = 1000     # Word 화면에서 만들 수 있는 열은 63개다. 그보다 훨씬 크면 조작된 값이다.
_OFF = {"0", "false", "off", "none"}
_MATH_TEXT = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _on(element) -> bool | None:
    """w:b, w:vanish 같은 켜짐/꺼짐 속성. 없으면 None."""
    if element is None:
        return None
    return str(element.get(qn("w:val"), "true")).lower() not in _OFF


def _children(element, tag: str):
    """바로 아래의 tag 요소. 내용 컨트롤(sdt)·변경 추적(ins) 껍질은 벗긴다."""
    for child in element:
        if child.tag == qn(tag):
            yield child
        elif child.tag in (qn("w:sdt"), qn("w:sdtContent"), qn("w:ins"), qn("w:customXml"), qn("w:smartTag")):
            yield from _children(child, tag)


# 워드 XML에서 바로 아래에 있는 문단과 표만 문서 순서대로 꺼낸다.
def _blocks(element):
    for child in element:
        if child.tag in (qn("w:p"), qn("w:tbl")):
            yield child
        elif child.tag in (qn("w:sdt"), qn("w:sdtContent"), qn("w:ins"), qn("w:customXml")):
            yield from _blocks(child)


# 앞의 값이 지정되지 않았을 때만 대신할 값을 반환한다.
def _first(value, fallback):
    return fallback if value is None else value


def _style_chain(style):
    """스타일과 바탕 스타일을 차례로 낸다. basedOn이 순환하는 문서는 한 바퀴에서 멈춘다."""
    seen = set()
    while style is not None and style.element not in seen:
        seen.add(style.element)
        yield style
        style = style.base_style


class _Styles:
    # 스타일을 ID로 빠르게 찾을 수 있도록 문서의 스타일 목록을 정리한다.
    def __init__(self, document) -> None:
        self._by_id = {s.style_id: s for s in document.styles} if document is not None else {}

    # ID에 해당하는 워드 스타일을 조회한다.
    def get(self, style_id):
        return self._by_id.get(style_id)

    # 스타일과 그 바탕 스타일에서 처음 지정된 글꼴 속성을 찾는다.
    def font(self, style_id, read):
        for style in _style_chain(self.get(style_id)):
            if style.type != 3 and (value := read(style.font)) is not None:     # 3 = 표 스타일
                return value
        return None

    # 스타일 상속을 따라 굵은 글자 지정 여부를 찾는다.
    def bold(self, style_id) -> bool | None:
        return self.font(style_id, lambda font: font.bold)


# 지정한 XML 경로에서 워드 스타일 ID를 읽는다.
def _style_id(element, path: str) -> str | None:
    found = element.find(path)
    return None if found is None else found.get(qn("w:val"))


def _table_format(table, styles: _Styles, row: int, column: int, rows: int, columns: int) -> dict:
    """표 스타일이 이 칸에 주는 {w:color, w:strike, w:dstrike}. 조건부 부분이 바탕보다 우선한다."""
    properties = table.find(qn("w:tblPr"))
    if properties is None:
        return {}
    look = properties.find(qn("w:tblLook"))
    bits = 0x04A0 if look is None else int(look.get(qn("w:val"), "04A0"), 16)

    # tblLook 속성이나 비트값으로 표 스타일 옵션이 켜졌는지 확인한다.
    def on(name, bit):
        value = None if look is None else look.get(qn(f"w:{name}"))
        return bool(bits & bit) if value is None else value not in _OFF

    first_row, first_column = on("firstRow", 0x20), on("firstColumn", 0x80)
    last_row = on("lastRow", 0x40) and row == rows - 1
    last_column = on("lastColumn", 0x100) and column == columns - 1
    top, left = first_row and row == 0, first_column and column == 0
    parts = [
        ("nwCell", top and left), ("neCell", top and last_column),
        ("swCell", last_row and left), ("seCell", last_row and last_column),
        ("firstRow", top), ("lastRow", last_row), ("firstCol", left), ("lastCol", last_column),
        ("band1Vert", not on("noVBand", 0x400) and (column - first_column) % 2 == 0),
        ("band2Vert", not on("noVBand", 0x400) and (column - first_column) % 2 == 1),
        ("band1Horz", not on("noHBand", 0x200) and (row - first_row) % 2 == 0),
        ("band2Horz", not on("noHBand", 0x200) and (row - first_row) % 2 == 1),
    ]
    chain = [s.element for s in _style_chain(styles.get(_style_id(table, f"{qn('w:tblPr')}/{qn('w:tblStyle')}")))]
    sources = [
        found for name, applies in parts if applies for element in chain
        for found in element.findall(qn("w:tblStylePr")) if found.get(qn("w:type")) == name
    ] + chain
    result = {}
    for source in sources:
        run = source.find(qn("w:rPr"))
        if run is None:
            continue
        for tag in ("w:color", "w:strike", "w:dstrike"):
            node = run.find(qn(tag))
            if node is not None:
                result.setdefault(tag, node.get(qn("w:val")) if tag == "w:color" else _on(node))
    return result


def _paragraph(paragraph, styles: _Styles, table: dict | None = None) -> tuple[str, int, int]:
    """(글자, 전체 글자 수, 굵은 글자 수). 숨김 글자와 삭제 추적 글자는 읽지 않는다."""
    table = table or {}
    paragraph_style = _style_id(paragraph, f"{qn('w:pPr')}/{qn('w:pStyle')}")
    paragraph_bold = styles.bold(paragraph_style)
    parts, total, bold = [], 0, 0
    strike = red = False

    # 글자에 직접 지정한 값 → 글자 스타일 → 문단 스타일 순서로 서식을 정한다.
    def inherited(properties, direct, read):
        if direct is not None:
            return direct
        if properties is not None:
            value = styles.font(_style_id(properties, qn("w:rStyle")), read)
            if value is not None:
                return value
        return styles.font(paragraph_style, read)

    # 글자 조각에 취소선과 빨간색 적용 여부를 함께 기록한다.
    def add(text):
        parts.append((strike, red, text))

    # 문단 안의 XML을 돌며 보이는 글자와 굵기·취소선·색 정보를 모은다.
    def walk(node) -> None:
        nonlocal total, bold, strike, red
        if node.tag in (_FALLBACK, qn("w:del"), qn("w:moveFrom"), qn("w:pPr"), qn("w:rPr")):
            return
        if node.tag == qn("w:r"):
            properties = node.find(qn("w:rPr"))

            # 글자 속성에서 켜짐/꺼짐 값을 읽는다. 속성이 없으면 None이다.
            def switch(tag):
                return None if properties is None else _on(properties.find(qn(tag)))

            if inherited(properties, switch("w:vanish"), lambda font: font.hidden):
                return
            value = None if properties is None else _on(properties.find(qn("w:b")))
            if value is None and properties is not None:
                value = styles.bold(_style_id(properties, qn("w:rStyle")))
            value = paragraph_bold if value is None else value
            previous = strike, red
            strike = bool(
                _first(inherited(properties, switch("w:strike"), lambda font: font.strike), table.get("w:strike"))
                or _first(inherited(properties, switch("w:dstrike"), lambda font: font.double_strike),
                          table.get("w:dstrike"))
            )
            color = None if properties is None else properties.find(qn("w:color"))
            red = is_red(_first(inherited(
                properties, None if color is None else color.get(qn("w:val")), lambda font: font.color.rgb,
            ), table.get("w:color")))
            for child in node:
                if child.tag == qn("w:t") and child.text:
                    add(child.text)
                    length = len(child.text.strip())
                    total += length
                    bold += length if value else 0
                elif child.tag == qn("w:tab"):
                    add("\t")
                elif child.tag in (qn("w:br"), qn("w:cr")):
                    add("\n")
                elif child.tag == qn("w:noBreakHyphen"):
                    add("-")
                else:
                    walk(child)     # 글상자 등
            strike, red = previous
            return
        if node.tag == _MATH_TEXT and node.text:
            add(node.text)
        if node.tag == qn("w:p") and parts:
            add("\n")
        for child in node:
            walk(child)

    for child in paragraph:
        walk(child)
    return rich_text(parts).strip(), total, bold


# 워드 표 XML을 병합·중첩·서식 정보가 담긴 Grid로 바꾼다.
def read_word_table(element, styles: _Styles) -> Grid:
    rows = list(_children(element, "w:tr"))
    cells: list[GridCell] = []
    open_cells: dict[int, GridCell] = {}     # 열 → 세로 병합이 열려 있는 칸
    columns = len(element.findall(f"{qn('w:tblGrid')}/{qn('w:gridCol')}"))
    header, leading = 0, True

    for row_number, row in enumerate(rows):
        properties = row.find(qn("w:trPr"))
        before = after = 0
        repeat = False
        if properties is not None:
            node = properties.find(qn("w:gridBefore"))
            before = 0 if node is None else int(node.get(qn("w:val"), 0))
            node = properties.find(qn("w:gridAfter"))
            after = 0 if node is None else int(node.get(qn("w:val"), 0))
            repeat = bool(_on(properties.find(qn("w:tblHeader"))))
        leading = leading and repeat
        header += leading

        column = before
        for tc in _children(row, "w:tc"):
            tc_properties = tc.find(qn("w:tcPr"))
            span, merge, shaded, horizontal = 1, None, False, None
            if tc_properties is not None:
                node = tc_properties.find(qn("w:gridSpan"))
                span = 1 if node is None else max(int(node.get(qn("w:val"), 1)), 1)
                node = tc_properties.find(qn("w:vMerge"))
                merge = None if node is None else node.get(qn("w:val"), "continue")
                node = tc_properties.find(qn("w:hMerge"))
                horizontal = None if node is None else node.get(qn("w:val"), "continue")
                node = tc_properties.find(qn("w:shd"))
                fill = "" if node is None else (node.get(qn("w:fill")) or "").upper()
                shaded = fill not in ("", "AUTO", "FFFFFF")

            texts, total, bold, tables = [], 0, 0, []
            for block in _blocks(tc):
                if block.tag == qn("w:tbl"):
                    child = read_word_table(block, styles)
                    caption = _caption_before(block, styles)
                    if not caption and texts and is_caption(texts[-1]):
                        caption = texts[-1]
                    child.title = caption or child.title
                    if child.title and texts and texts[-1] == child.title:
                        texts.pop()
                    tables.append(child)
                    continue
                formats = _table_format(element, styles, row_number, column, len(rows), columns or column + span)
                text, length, bold_length = _paragraph(block, styles, formats)
                if text:
                    texts.append(text)
                total += length
                bold += bold_length
            text = "\n".join(texts)

            origin = open_cells.get(column) if merge == "continue" else None
            if origin is not None and (origin.end_row != row_number or origin.end_column != column + span):
                origin = None
            if origin is None and horizontal == "continue" and cells and cells[-1].row == row_number:
                origin = cells[-1]
                origin.end_column = column + span
            elif origin is not None:
                origin.end_row = row_number + 1
            if origin is not None:
                if text and text != origin.text:
                    origin.text = "\n".join(filter(None, (origin.text, text)))
                origin.children.extend(tables)
            else:
                cell = GridCell(
                    row_number, column, row_number + 1, column + span, text,
                    bold == total if total else None, shaded, tables,
                )
                cells.append(cell)
                if merge == "restart":
                    open_cells[column] = cell
                else:
                    open_cells.pop(column, None)
            column += span
        columns = max(columns, column + after)

    if columns > _MAX_COLUMNS:
        raise ParseError(f"표의 열 수가 너무 많습니다 ({columns}열, 최대 {_MAX_COLUMNS}열).")
    title = ""
    caption = element.find(f"{qn('w:tblPr')}/{qn('w:tblCaption')}")
    if caption is not None:
        title = caption.get(qn("w:val"), "").strip()
    return Grid(len(rows), columns, cells, title=title, header_hint=header or None, hint_is_explicit=header > 0)


def _caption_before(element, styles: _Styles) -> str:
    """바로 앞 문단이 '캡션' 스타일이면 표 제목으로 본다."""
    previous = element.getprevious()
    if previous is None or previous.tag != qn("w:p"):
        return ""
    style = styles.get(_style_id(previous, f"{qn('w:pPr')}/{qn('w:pStyle')}"))
    name = "" if style is None else (style.name or "").lower()
    text = _paragraph(previous, styles)[0]
    if ("caption" not in name and "캡션" not in name) or not text:
        return ""
    # 그림 캡션을 표 제목으로 가져오지 않는다.
    return "" if plain(text).startswith(("그림", "Figure")) and not is_caption(text) else text


def visually_prominent_title(paragraph, document) -> bool:
    """Require independent alignment and font-size evidence for an unstyled title."""
    text = paragraph.text.strip()
    element = paragraph._p
    if (
        not text or len(text) > 100 or text.endswith((".", "다."))
        or is_caption(text) or element.getparent() is not document.element.body
        or paragraph.alignment != WD_ALIGN_PARAGRAPH.CENTER
    ):
        return False
    body_size = document.styles.default(1)
    baseline = body_size.font.size.pt if body_size and body_size.font.size else 11
    styled = sum(
        len(run.text.strip()) for run in paragraph.runs
        if run.font.size is not None and run.font.size.pt >= max(16, baseline * 1.4)
    )
    return styled >= len(text.replace("\n", "")) * 0.8
