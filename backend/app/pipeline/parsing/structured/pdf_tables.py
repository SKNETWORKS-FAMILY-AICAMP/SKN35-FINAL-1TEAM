"""Docling PDF 표 변환과 원본 PDF 좌표 기반 보완."""

import itertools
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import closing
from ctypes import addressof, byref, c_uint
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from itertools import groupby
from statistics import median

from pypdfium2 import PdfDocument, raw

from .table_grid import Grid, GridCell, grid_texts, is_red, plain, rich_text

# 글자 사이 간격이 이보다 넓을 때만 띄어 쓴다. 보통의 띄어쓰기는 PDF의 공백 문자로 읽는다.
_X_TOLERANCE = 3.0

Box = tuple[float, float, float, float]     # (x0, top, x1, bottom), 페이지 왼쪽 위 기준

_TOLERANCE = 2.0


@dataclass
class PdfTable:
    box: Box
    grid: Grid


# 사각형 좌표에서 가로와 세로의 가운데 지점을 계산한다.
def center(item) -> tuple[float, float]:
    return (item["x0"] + item["x1"]) / 2, (item["top"] + item["bottom"]) / 2


# 주어진 글자를 모두 포함하는 가장 작은 사각형 좌표를 구한다.
def bounds(chars) -> tuple[float, float, float, float]:
    return (
        min(c["x0"] for c in chars), min(c["top"] for c in chars),
        max(c["x1"] for c in chars), max(c["bottom"] for c in chars),
    )


# 점이 사각형 안이나 경계에 있는지 확인한다.
def contains(box: Box, point: tuple[float, float]) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


# 서로 가까운 좌표는 하나로 묶고 대표 좌표를 오름차순으로 반환한다.
def _coordinates(values) -> list[float]:
    result: list[float] = []
    for value in sorted(values):
        if not result or value - result[-1] > _TOLERANCE:
            result.append(value)
    return result


# 입력값에 가장 가까운 좌표의 위치를 반환한다.
def _index(coordinates: list[float], value: float) -> int:
    return min(range(len(coordinates)), key=lambda i: abs(coordinates[i] - value))


def _narrow_gaps(text) -> set[int]:
    """pdfium이 자간을 보고 만들어 넣은 공백 중 낱말 띄어쓰기보다 좁은 것의 번호.

    Word의 '한글-숫자 간격 자동 조절' 틈을 공백으로 읽지 않기 위함이다.
    띄어쓰기 폭은 글꼴마다 달라서, 같은 페이지의 보통 폭(중앙값)과 비교한다.
    """
    ratios: dict[int, float] = {}
    for index in range(1, text.count_chars() - 1):
        if raw.FPDFText_GetUnicode(text, index) != 32 or raw.FPDFText_IsGenerated(text, index) != 1:
            continue
        left = text.get_charbox(index - 1, loose=True)
        right = text.get_charbox(index + 1, loose=True)
        size = left[3] - left[1]
        if size > 0 and abs(left[1] - right[1]) < 3 and 0 <= right[0] - left[2] < size * 0.6:
            ratios[index] = (right[0] - left[2]) / size
    if not ratios:
        return set()
    usual = median(ratios.values())
    return {index for index, ratio in ratios.items() if ratio < usual * 0.82}


def page_chars(page) -> list[dict]:
    """pypdfium2 페이지의 글자를 글자 좌표 형식(왼쪽 위 기준)으로 돌려준다."""
    height = page.get_height()
    with closing(page.get_textpage()) as text:
        chars = _page_chars(text, height)
        hidden = _hidden_indexes(page, text)
    chars = [char for char in chars if char.pop("index") not in hidden]
    # 취소선은 글자 속성이 아니라 얇은 가로선(도형)이다. 글자 가운데 높이를 지나는 선만 인정한다.
    rules = []
    for path in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
        left, bottom, right, top = path.get_bounds()
        if top - bottom <= 2.5 and right - left >= 3:
            rules.append((left, right, height - (top + bottom) / 2))
    marked = _strikeout_boxes(page, height)
    for char in chars:
        x, size = (char["x0"] + char["x1"]) / 2, char["bottom"] - char["top"]
        char["strike"] = any(
            left <= x <= right and char["top"] + 0.35 * size <= y <= char["top"] + 0.75 * size
            for left, right, y in rules
        ) or any(contains(box, center(char)) for box in marked)
    return chars


def _strikeout_boxes(page, height: float) -> list[Box]:
    """PDF 편집기의 취소선 주석이 덮는 영역 (왼쪽 위 기준)."""
    boxes = []
    for number in range(raw.FPDFPage_GetAnnotCount(page)):
        annotation = raw.FPDFPage_GetAnnot(page, number)
        if not annotation:
            continue
        try:
            if raw.FPDFAnnot_GetSubtype(annotation) != raw.FPDF_ANNOT_STRIKEOUT:
                continue
            quad = raw.FS_QUADPOINTSF()
            for index in range(raw.FPDFAnnot_CountAttachmentPoints(annotation)):
                if raw.FPDFAnnot_GetAttachmentPoints(annotation, index, byref(quad)):
                    xs = (quad.x1, quad.x2, quad.x3, quad.x4)
                    ys = (quad.y1, quad.y2, quad.y3, quad.y4)
                    boxes.append((min(xs), height - max(ys), max(xs), height - min(ys)))
        finally:
            raw.FPDFPage_CloseAnnot(annotation)
    return boxes


# 페이지에서 화면에 보이지 않는 글자의 번호를 찾는다.
# 투명 글자 방식, 불투명도 0, 그리고 밝은 글자인데 그 자리에 색 차이가 없는 경우(흰 바탕의 흰 글자)다.
# shortcut: 도형으로 덮거나 어두운 바탕에 어두운 색으로 숨긴 글자는 찾지 않는다. 필요하면 모든 글자를 화면 대조할 것.
def _hidden_indexes(page, text) -> set[int]:
    hidden, light = set(), []
    for index in range(text.count_chars()):
        code = raw.FPDFText_GetUnicode(text, index)
        if code in (0, 10, 13) or chr(code).isspace():
            continue
        item = raw.FPDFText_GetTextObject(text, index)
        mode = raw.FPDFTextObj_GetTextRenderMode(item) if item else None
        channels = [c_uint() for _ in range(4)]
        filled = raw.FPDFText_GetFillColor(text, index, *channels)
        if mode == raw.FPDF_TEXTRENDERMODE_INVISIBLE or (
            filled and mode == raw.FPDF_TEXTRENDERMODE_FILL and channels[3].value == 0
        ):
            hidden.add(index)
        elif filled and min(channel.value for channel in channels[:3]) >= 235:
            light.append(index)
    # 화면 좌표와 글자 좌표가 어긋나는 회전·잘라내기 페이지는 화면 대조를 하지 않는다.
    if not light or page.get_rotation() or any(abs(value) > 0.01 for value in page.get_cropbox()[:2]):
        return hidden
    height = page.get_height()
    scale = min(2, 3500 / max(page.get_width(), height))    # 큰 페이지는 줄여 그려 메모리를 제한한다.
    with closing(page.render(scale=scale)) as bitmap:
        image = bitmap.to_numpy()
        for index in light:
            left, bottom, right, top = text.get_charbox(index, loose=True)
            region = image[
                max(int((height - top) * scale) - 1, 0):max(int((height - bottom) * scale) + 2, 0),
                max(int(left * scale) - 1, 0):max(int(right * scale) + 2, 0), :3,
            ]
            if not region.size or int((region.max(axis=(0, 1)) - region.min(axis=(0, 1))).max()) <= 8:
                hidden.add(index)
    return hidden


# 보이지 않는 글자를 지운 PDF 사본을 만든다. (숨긴 글자 수, 모두 지웠는지)를 반환한다.
def remove_hidden_text(path: str, target: str) -> tuple[int, bool]:
    total, complete = 0, True
    with PdfDocument(path) as pdf:
        for number in range(len(pdf)):
            with closing(pdf[number]) as page:
                objects: dict[int, list] = {}    # 글자 객체 → [객체, 전부 숨김인지]
                with closing(page.get_textpage()) as text:
                    hidden = _hidden_indexes(page, text)
                    if not hidden:
                        continue
                    total += len(hidden)
                    for index in range(text.count_chars()):
                        code = raw.FPDFText_GetUnicode(text, index)
                        if code in (0, 10, 13) or chr(code).isspace():
                            continue
                        item = raw.FPDFText_GetTextObject(text, index)
                        if not item:
                            complete = complete and index not in hidden
                            continue
                        entry = objects.setdefault(addressof(item.contents), [item, True])
                        entry[1] = entry[1] and index in hidden
                    # 한 객체에 보이는 글자와 숨긴 글자가 섞이면 객체 단위로는 지울 수 없다.
                    complete = complete and all(
                        entry[1] or not any(
                            addressof(found.contents) == key for index in hidden
                            if (found := raw.FPDFText_GetTextObject(text, index))
                        )
                        for key, entry in objects.items()
                    )
                for item, removable in objects.values():
                    if not removable:
                        continue
                    if raw.FPDFPage_RemoveObject(page, item):
                        raw.FPDFPageObj_Destroy(item)
                    else:       # 묶음(Form) 안의 글자
                        complete = False
                complete = bool(raw.FPDFPage_GenerateContent(page)) and complete
        if total:
            pdf.save(target)
    return total, complete


# PDF 글자의 채우기 색이 빨강 계열인지 확인한다.
def _is_red_char(text, index: int) -> bool:
    channels = [c_uint() for _ in range(4)]
    if not raw.FPDFText_GetFillColor(text, index, *channels):
        return False
    return is_red("".join(f"{channel.value:02X}" for channel in channels[:3]))


def mark_text(text: str, chars: list[dict]) -> str:
    """추출한 문장에서 원본 글자가 빨갛거나 취소선인 부분을 표시한다. chars는 그 문장 영역의 글자."""
    if not any(c.get("red") or c.get("strike") for c in chars if not c["text"].isspace()):
        return text
    source = [c for line in _lines(chars) for c in line if not c["text"].isspace()]
    places = [i for i, value in enumerate(text) if not value.isspace()]
    matcher = SequenceMatcher(
        None, "".join(c["text"] for c in source), "".join(text[i] for i in places), autojunk=False,
    )
    flags = {}
    for start, target, size in matcher.get_matching_blocks():
        for offset in range(size):
            char = source[start + offset]
            flags[places[target + offset]] = (char.get("strike", False), char.get("red", False))
    # 낱말 사이 공백은 앞뒤 서식이 같을 때만 같은 표시에 넣는다.
    for before, after in itertools.pairwise(places):
        if flags.get(before) == flags.get(after):
            flags.update(dict.fromkeys(range(before + 1, after), flags.get(before, (False, False))))
    return rich_text((*flags.get(i, (False, False)), value) for i, value in enumerate(text))


# 가운데 점이 사각형 안에 있는 글자만 고른다.
def chars_in(box: Box, chars: list[dict]) -> list[dict]:
    return [c for c in chars if contains(box, center(c))]


_PDF_PUNCTUATION = str.maketrans("‘’“”–—", "''\"\"--")


def _comparison_text(text: str) -> str:
    return "".join(text.translate(_PDF_PUNCTUATION).split())


def same_glyphs_reordered(source: str, extracted: str) -> bool:
    """두 글이 같은 글자로만 이뤄졌는데 순서만 다른지 (공백 무시).
    PDF 글자를 그리는 순서가 화면 순서와 다르면 Docling이 줄을 뒤바꿔 잇는다 (diff 경계 N-10)."""
    original, other = _comparison_text(source), _comparison_text(extracted)
    return bool(original) and original != other and Counter(original) == Counter(other)


def reorder_by_position(text: str, chars: list[dict], box: Box) -> str:
    """글자가 같고 순서만 다르면 화면 위치(위→아래, 왼→오른) 순서로 다시 쓴 글을, 아니면 원래 글을 돌려준다."""
    source = join_lines(chars, box)
    return source if same_glyphs_reordered(source, plain(text)) else text


def _partition_child_chars(cell: GridCell, cell_chars: list[dict]):
    # Child tables claim their own area before the parent text is reconstructed.
    child_boxes = [
        [child_cell.box for child_cell in child.cells if child_cell.box is not None]
        for child in cell.children
    ]
    child_regions = [
        (min(b[0] for b in boxes), min(b[1] for b in boxes),
         max(b[2] for b in boxes), max(b[3] for b in boxes))
        if boxes else None
        for boxes in child_boxes
    ]
    child_chars: list[list[dict]] = [[] for child in cell.children]
    own_chars = []
    unresolved = []
    for char in cell_chars:
        point = center(char)
        matches = [
            i for i, region in enumerate(child_regions)
            if region is not None and contains(region, point)
        ]
        if len(matches) == 1:
            child_chars[matches[0]].append(char)
        elif matches:
            unresolved.append(char)
        else:
            own_chars.append(char)
    return child_chars, own_chars, unresolved


def restore_cell_text(grid: Grid, box: Box, chars: list[dict]) -> list[dict]:
    """Restore text with an unambiguous cell location and return unresolved PDF words."""
    owners: dict[int, int] = {}
    cell_texts: dict[int, str] = {}

    def restore(table: Grid, inside: list[dict]) -> list[dict]:
        located = [cell for cell in table.cells if cell.box is not None]
        assigned: list[list[dict]] = [[] for cell in located]
        unresolved = []
        missing: list[Counter] = []     # 칸마다 좌표상 칸 안에 있는데 Docling 글에는 없는 글자
        surplus = []                    # Docling 글에 칸 밖 글자가 더 있는 칸
        for char in inside:
            point = center(char)
            matches = [i for i, cell in enumerate(located) if contains(cell.box, point)]
            if len(matches) == 1:
                assigned[matches[0]].append(char)
            else:
                unresolved.append(char)

        for cell, cell_chars in zip(located, assigned):
            child_chars, own_chars, ambiguous = _partition_child_chars(cell, cell_chars)
            unresolved.extend(ambiguous)
            for child, source_chars in zip(cell.children, child_chars):
                unresolved.extend(restore(child, source_chars))

            source = join_lines(own_chars, cell.box)
            original = _comparison_text(source)
            extracted = _comparison_text(plain(cell.text))
            missing.append(Counter(original) - Counter(extracted))
            if original and original != extracted:
                # Docling 글이 칸 안 글자의 일부면(빠진 글자가 있거나 그리는 순서 때문에 줄이 뒤바뀐 경우) 좌표 순서로 다시 쓴다
                if Counter(extracted) <= Counter(original):
                    cell.text = source
                # Docling 글에 남는 글자가 있으면 옆 칸 글자를 잘못 받았는지 나중에 표 전체를 보고 정한다
                elif Counter(original) <= Counter(extracted):
                    surplus.append((cell, source, own_chars, len(missing) - 1, Counter(extracted) - Counter(original)))
                else:
                    unresolved.extend(own_chars)
            owners.update((id(char), id(cell)) for char in own_chars)
            cell_texts[id(cell)] = _comparison_text(plain(cell.text))
        # 남는 글자가 다른 칸이 Docling에서 잃은 글자면(예: 줄바꿈된 '90일 경과'의 '경과'가 옆 칸으로 감) 좌표 글을 쓴다.
        # 다른 칸 어딘가에 있다는 것만으로는 부족하다 ('0'처럼 흔한 글자는 어디에나 있다)
        # 남는 글자는 낱말 통째여야 한다 (칸 경계에 걸린 글자 하나 때문에 'cost'가 'cos'가 되지 않게)
        for cell, source, own_chars, index, extra in surplus:
            others = sum((count for i, count in enumerate(missing) if i != index), Counter())
            original = _comparison_text(source)
            stray = sum(
                (Counter(word) for word in map(_comparison_text, plain(cell.text).split()) if word not in original),
                Counter(),
            )
            if extra <= others and stray == extra:
                cell.text = source
                cell_texts[id(cell)] = _comparison_text(plain(source))
            else:
                unresolved.extend(own_chars)
        return unresolved

    inside = chars_in(box, chars)
    unresolved = restore(grid, inside)
    if not unresolved:
        return []
    represented = _comparison_text(plain("".join(grid_texts(grid))))
    unresolved_ids = {id(char) for char in unresolved}
    fallback = []
    for line in _lines(inside):
        for run in _line_word_runs(line):
            # A short visual gap can join text from neighboring cells into one PDF word.
            for owner, glyphs in groupby(run, key=lambda char: owners.get(id(char))):
                segment = list(glyphs)
                if unresolved_ids.isdisjoint(id(char) for char in segment):
                    continue
                word = _word_from_run(segment)
                if _comparison_text(word["text"]) not in cell_texts.get(owner, represented):
                    fallback.append(word)
    return fallback


def mark_grid(grid: Grid, box: Box, chars: list[dict]) -> None:
    """표 구조를 확정한 뒤 칸과 제목에 표시를 단다. (구조 판정은 표시 없는 글자로 한다)"""
    if grid.title:
        above = (box[0] - 2, box[1] - 40, box[2] + 2, box[1])
        grid.title = mark_text(grid.title, chars_in(above, chars))
    for cell in grid.cells:
        if cell.box:
            cell.text = mark_text(cell.text, chars_in(cell.box, chars))
        for child in cell.children:
            mark_grid(child, cell.box or box, chars)


# 텍스트 페이지의 글자를 좌표·크기·굵기·색 정보가 있는 목록으로 바꾼다.
def _page_chars(text, height: float) -> list[dict]:
    narrow = _narrow_gaps(text)
    chars: list[dict] = []
    for index in range(text.count_chars()):
        code = raw.FPDFText_GetUnicode(text, index)
        if code in (0, 10, 13) or 0xD800 <= code <= 0xDFFF:
            continue
        if index in narrow:
            continue
        # pdfium은 줄 끝의 하이픈을 0x02로 알려준다 (예: 'FR-' + 다음 줄 '003').
        value = "-" if code in (2, 0xFFFE) else chr(code)
        left, bottom, right, top = text.get_charbox(index, loose=True)
        if right <= left or top <= bottom:
            # 넓이가 없는 공백은 앞 글자 뒤에 붙여 낱말 경계만 남긴다.
            if not value.isspace() or not chars:
                continue
            previous = chars[-1]
            left, right = previous["x1"], previous["x1"] + 0.1
            top, bottom = height - previous["top"], height - previous["bottom"]
        chars.append({
            "index": index, "text": value, "x0": left, "x1": right, "top": height - top, "bottom": height - bottom,
            "doctop": height - top, "upright": True, "size": top - bottom,
            "bold": raw.FPDFText_GetFontWeight(text, index) >= 700,
            "red": _is_red_char(text, index),
        })
    return chars


# 글자를 세로 위치에 따라 줄로 묶고 각 줄은 왼쪽부터 정렬한다.
def _lines(chars):
    lines = []
    for char in sorted(chars, key=lambda c: c["bottom"]):
        if not lines or char["bottom"] - lines[-1][0] > 3:
            lines.append((char["bottom"], []))
        lines[-1][1].append(char)
    return [sorted(line, key=lambda c: c["x0"]) for _, line in lines]


# 공백과 글자 사이 간격을 기준으로 한 줄을 단어로 나눈다.
def _line_word_runs(line):
    word = None
    right = 0.0
    for char in line:
        if char["text"].isspace():
            if word:
                yield word
            word = None
            continue
        if word is None or char["x0"] - right > _X_TOLERANCE:
            if word:
                yield word
            word = [char]
            right = char["x1"]
        else:
            word.append(char)
            right = max(right, char["x1"])
    if word:
        yield word


def _word_from_run(run: list[dict]) -> dict:
    x0, top, x1, bottom = bounds(run)
    return dict(run[0], text="".join(char["text"] for char in run), x0=x0, top=top, x1=x1, bottom=bottom)


def _line_words(line) -> list[dict]:
    return [_word_from_run(run) for run in _line_word_runs(line)]


# 글자를 줄과 단어로 나눠 읽는 순서대로 반환한다.
def words(chars) -> list[dict]:
    return [word for line in _lines(chars) for word in _line_words(line)]


# 셀 안의 각 줄을 공백으로 연결한 텍스트로 만든다.
def cell_lines(chars) -> list[str]:
    return [" ".join(word["text"] for word in _line_words(line)) for line in _lines(chars)]


def join_lines(chars, box: Box) -> str:
    """칸 안에서 자동 줄바꿈된 줄을 한 줄로 잇는다.

    보통은 낱말 사이에서 넘어가므로 띄어 쓴다. 기호에서 끊겼거나,
    칸 끝까지 찬 줄 다음에 한 글자만 넘어간 경우(낱말 중간)는 붙여 쓴다.
    """
    lines = cell_lines(chars)
    if not lines:
        return ""
    right_edge = max((c["x1"] for c in chars), default=box[2])
    value = lines[0].strip()
    for previous, line in itertools.pairwise(lines):
        current = line.strip()
        symbol = current.startswith(("-", ")", ".", ",")) or value.endswith(("-", "(", "_", "/"))
        size = max((c["size"] for c in chars), default=10)
        orphan = len(current) == 1 and not previous.endswith(" ") and box[2] - right_edge < size * 2
        # '입력·약' + '관 동의'처럼 가운뎃점으로 이은 긴 낱말은 글자 중간에서 넘어간다.
        head = current.split(" ", 1)[0]
        broken = "·" in value.rsplit(" ", 1)[-1] and len(head) == 1 and head not in "수및등후중시전내외"
        value += ("" if symbol or orphan or broken else " ") + current
    return value


# 공백을 제외한 글자의 절반보다 많이 굵으면 굵은 글자로 판단한다.
def _is_bold(chars) -> bool | None:
    visible = [c for c in chars if not c["text"].isspace()]
    if not visible:
        return None
    return sum(c["bold"] for c in visible) * 2 > len(visible)


def _line_tables(page, crop: Box | None):
    """표 선의 연결 성분마다 닫힌 칸을 찾는다. 중첩 표의 선은 별도 성분이다."""
    import cv2

    width, height = page.get_size()
    left, top, right, bottom = crop or (0, 0, width, height)
    scale = min(2, 3500 / max(width, height))
    with closing(page.render(scale=scale, grayscale=True)) as bitmap:
        image = bitmap.to_numpy()
        if image.ndim == 3:
            image = image[:, :, 0]
        x = max(0, int(left * scale) - 6)
        y = max(0, int(top * scale) - 6)
        image = image[y:int(bottom * scale) + 7, x:int(right * scale) + 7]
        if not image.size:
            return []
        mask = cv2.threshold(image, 135, 255, cv2.THRESH_BINARY_INV)[1]
    horizontal = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (round(16 * scale), 1)))
    vertical = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, round(12 * scale))))
    lines = cv2.bitwise_or(horizontal, vertical)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(lines)

    # 이미지 좌표와 크기를 PDF 페이지의 사각형 좌표로 바꾼다.
    def to_pdf(x0, y0, w, h):
        return ((x + x0) / scale, (y + y0) / scale, (x + x0 + w) / scale, (y + y0 + h) / scale)

    found = []
    for label, (x0, y0, w, h, _) in enumerate(stats[1:], 1):
        if w < 20 * scale or h < 12 * scale:
            continue
        inside = (labels[y0:y0 + h, x0:x0 + w] != label).astype("uint8")
        _, _, holes, _ = cv2.connectedComponentsWithStats(inside, connectivity=4)
        cells = [
            to_pdf(x0 + cx, y0 + cy, cw, ch)
            for cx, cy, cw, ch, area in holes[1:]
            if cx > 0 and cy > 0 and cx + cw < w and cy + ch < h
            and cw > 4 * scale and ch > 4 * scale and area >= 0.95 * cw * ch
        ]
        if cells:
            found.append((to_pdf(x0, y0, w, h), cells))
    return found


# 선으로 그려진 칸을 찾아 중첩 관계가 있는 표 목록으로 만든다.
def read_pdf_tables(page, chars: list[dict], crop: Box | None = None) -> list[PdfTable]:
    found = sorted(_line_tables(page, crop), key=lambda entry: _area(entry[0]))
    tables: list[PdfTable] = []
    for box, boxes in found:
        xs = _coordinates(v for cell in boxes for v in (cell[0], cell[2]))
        ys = _coordinates(v for cell in boxes for v in (cell[1], cell[3]))
        # 분리선 두께 때문에 생긴 가까운 경계를 하나로 취급한다.
        cells = []
        attached = []
        for cell in sorted(boxes, key=lambda b: (b[1], b[0])):
            row, column = _index(ys, cell[1]), _index(xs, cell[0])
            end_row, end_column = _index(ys, cell[3]), _index(xs, cell[2])
            if end_row <= row or end_column <= column:
                continue
            children = [table for table in tables if _inside(table.box, cell)]
            attached.extend(children)
            own = [c for c in chars if contains(cell, center(c))
                   and not any(contains(child.box, center(c)) for child in children)]
            cells.append(GridCell(
                row, column, end_row, end_column, join_lines(own, cell), _is_bold(own),
                children=[child.grid for child in children], box=cell,
            ))
        if len(cells) >= 2 or attached:
            tables = [table for table in tables if table not in attached]
            tables.append(PdfTable(box, Grid(len(ys) - 1, len(xs) - 1, cells)))
    return tables


# 사각형의 가로 길이와 세로 길이로 넓이를 계산한다.
def _area(box: Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


# 두 사각형의 겹친 넓이가 둘 중 큰 쪽의 75% 이상이면 같은 영역으로 본다.
def mostly_same(a: Box, b: Box) -> bool:
    shared = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return boxes_overlap(a, b) and _area(shared) >= 0.75 * max(_area(a), _area(b))


# 1포인트 오차를 허용해 안쪽 사각형이 바깥 사각형에 들어가는지 확인한다.
def _inside(inner: Box, outer: Box) -> bool:
    return (outer[0] - 1 <= inner[0] and outer[1] - 1 <= inner[1]
            and inner[2] <= outer[2] + 1 and inner[3] <= outer[3] + 1
            and _area(inner) < 0.97 * _area(outer))


# 안쪽 사각형 전체가 바깥 사각형의 경계 안에 있는지 확인한다.
def box_contains(outer: Box, inner: Box) -> bool:
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[2] <= outer[2] and inner[3] <= outer[3])


# 두 사각형이 넓이를 가진 영역에서 겹치는지 확인한다.
def boxes_overlap(a: Box, b: Box) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def find_missing_pdf_tables(
    page, chars: list[dict], known: list[Box], captions: Sequence[Box] = (),
    *, include_header_only: bool = False, previous: Sequence[Box] = (),
) -> list[PdfTable]:
    """Docling이 놓친 선 표와 캡션이 있는 정렬 표를 찾는다. previous는 앞 페이지의 표 위치다."""
    if not chars:
        return []
    height = page.get_height()
    # 표 후보가 이미 설명하는 벡터 도형만 있으면 페이지 영상 분석이 필요 없다.
    ruled = []
    for path in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
        left, bottom, right, top = path.get_bounds()
        path_box = left, height - top, right, height - bottom
        if max(right - left, top - bottom) >= 20 and not any(
            box_contains((x0 - 3, y0 - 3, x1 + 3, y1 + 3), path_box)
            for x0, y0, x1, y1 in known
        ):
            ruled = [
                table for table in read_pdf_tables(page, chars)
                if not any(boxes_overlap(table.box, box) for box in known)
                and table.grid.columns >= 2
                and (
                    (table.grid.rows >= 2 and sum(bool(cell.text or cell.children) for cell in table.grid.cells) >= 3)
                    or (
                        include_header_only and table.grid.rows == 1
                        and len(table.grid.cells) >= 2
                        and all(cell.text and cell.bold for cell in table.grid.cells)
                    )
                    # 앞 페이지 표가 넘어와 페이지 맨 위에 한 줄만 남은 경우 (Docling은 머리글로 보고 버린다)
                    or (
                        table.grid.rows == 1 and table.box[1] <= height * 0.12
                        and all(cell.text for cell in table.grid.cells)
                        and any(
                            abs(table.box[0] - x0) <= 8 and table.box[2] <= x1 + 8
                            and table.box[2] - table.box[0] >= 0.85 * (x1 - x0)
                            for x0, _, x1, _ in previous
                        )
                    )
                )
            ]
            break
    for table in ruled:
        if table.grid.rows == 1 and not all(cell.bold for cell in table.grid.cells):
            table.grid.header_hint = 0      # 굵지 않은 한 줄은 헤더가 아니라 넘어온 데이터 행이다.
    found = list(ruled)
    for caption in captions:
        region = []
        previous = caption[3]
        below = [c for c in chars if c["top"] >= caption[3]]
        for line in _lines(below):
            top = min(c["top"] for c in line)
            if top - previous > 24 or len(_line_runs(line)) < 2:
                break
            region.extend(line)
            previous = max(c["bottom"] for c in line)
        if not region:
            continue
        box = bounds(region)
        if any(boxes_overlap(box, other) for other in [*known, *(table.box for table in found)]):
            continue
        grid = _aligned_grid(region)
        if grid and len(grid.cells) == grid.rows * grid.columns:
            found.append(PdfTable(box, grid))
    return sorted(found, key=lambda table: (table.box[1], table.box[0]))


def _docling_spacing(text: str, own: list[dict]) -> str:
    """좁은 칸에서 한 글자씩 줄이 바뀐 낱말('인/수')을 PDF 좌표로 다시 만든 칸(join_lines)처럼 붙인다.

    Docling은 칸 안 줄바꿈을 늘 띄어 써서('인 수') 같은 표가 쪽을 넘어 좌표로 다시 만든
    조각('인수')과 글자가 달라진다. 모든 줄이 한글 한 글자이고 Docling 글자가 그 줄들을
    공백으로 이은 것과 똑같을 때만 바꾼다. (줄 안 띄어쓰기는 Docling 쪽이 더 정확해서 건드리지 않는다)
    """
    if not text or not own:
        return text
    lines = [line.strip() for line in cell_lines(own)]
    single = len(lines) >= 2 and all(len(line) == 1 and "가" <= line <= "힣" for line in lines)
    return "".join(lines) if single and text == " ".join(lines) else text


def grid_from_docling(table, page, chars: list[dict]) -> Grid:
    """Docling이 인식한 표를 Grid로. 굵기는 원본 PDF에서 읽는다."""
    cells, header_rows = [], set()
    for source in table.data.table_cells:
        if not (
            0 <= source.start_row_offset_idx < source.end_row_offset_idx <= table.data.num_rows
            and 0 <= source.start_col_offset_idx < source.end_col_offset_idx <= table.data.num_cols
        ):
            continue
        bold = box = None
        text = source.text.strip()
        if source.bbox is not None:
            area = source.bbox.to_top_left_origin(page.get_height())
            box = (area.l, area.t, area.r, area.b)
            own = [c for c in chars if contains(box, center(c))]
            bold = _is_bold(own)
            text = _docling_spacing(text, own)
        if source.column_header:
            header_rows.update(range(source.start_row_offset_idx, source.end_row_offset_idx))
        cells.append(GridCell(
            source.start_row_offset_idx, source.start_col_offset_idx,
            source.end_row_offset_idx, source.end_col_offset_idx,
            text, bold, box=box,
        ))
    hint = 0
    while hint in header_rows:
        hint += 1
    return Grid(table.data.num_rows, table.data.num_cols, cells, header_hint=hint or None)


# 한 줄의 단어를 큰 가로 간격을 기준으로 묶음으로 나눈다.
def _line_runs(line):
    runs = []
    for word in _line_words(line):
        if not runs or word["x0"] - runs[-1][-1]["x1"] >= 9:
            runs.append([])
        runs[-1].append(word)
    return runs


# 이미 찾은 표를 제외한 영역에 표처럼 나뉜 줄이 둘 이상 있는지 확인한다.
def has_unclaimed_table_text(chars: list[dict], known: Sequence[Box]) -> bool:
    outside = [c for c in chars if not any(contains(box, center(c)) for box in known)]
    return sum(len(_line_runs(line)) >= 2 for line in _lines(outside)) >= 2


# Camelot 모델의 이미지 크기 설정을 현재 Transformers 형식에 맞춘다.
def _prepare_camelot_models() -> None:
    from camelot.parsers.ml import MachineLearning

    models = MachineLearning()._load_models()
    for processor in (models.det_processor, models.str_processor):
        size = processor.size
        # Camelot 2.2 보정은 dict에만 적용된다. Transformers 5는 SizeDict를 반환한다.
        if set(dict(size)) == {"longest_edge"}:
            size["shortest_edge"] = size["longest_edge"]


def read_camelot_tables(path: str, number: int, height: float, chars: list[dict]) -> list[PdfTable]:
    """Table Transformer의 구조에 PDFium의 원본 문자를 배치한다."""
    from camelot import read_pdf

    _prepare_camelot_models()
    raw_tables = read_pdf(
        path, pages=str(number), flavor="ml", ocr=False, backend="pdfium", use_fallback=False,
    )
    candidates = []
    for table in raw_tables:
        columns, rows = table.cols, table.rows
        if len(rows) < 2 or len(columns) < 2:
            continue
        spans = {}
        covered = set()
        for r0, c0, r1, c1 in (table.parse or {}).get("spans", ()):
            if not (0 <= r0 <= r1 < len(rows) and 0 <= c0 <= c1 < len(columns)):
                continue
            slots = {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
            if not covered.isdisjoint(slots):
                continue
            covered.update(slots)
            spans[r0, c0] = r1, c1
        boxes = []
        for row, (top, _) in enumerate(rows):
            for column, (left, _) in enumerate(columns):
                if (row, column) in covered and (row, column) not in spans:
                    continue
                last_row, last_column = spans.get((row, column), (row, column))
                box = (left, height - top, columns[last_column][1], height - rows[last_row][1])
                boxes.append((row, column, last_row + 1, last_column + 1, box))
        bounds = (columns[0][0], height - rows[0][0], columns[-1][1], height - rows[-1][1])
        candidates.append((bounds, len(rows), len(columns), boxes))

    found: list[PdfTable] = []
    for bounds, rows, columns, boxes in sorted(candidates, key=lambda item: _area(item[0])):
        page_chars = [char for char in chars if contains(bounds, center(char))]
        cells = []
        attached = []
        for row, column, end_row, end_column, box in boxes:
            children = [table for table in found if _inside(table.box, box)]
            attached.extend(children)
            own = [
                char for char in page_chars if contains(box, center(char))
                and not any(contains(child.box, center(char)) for child in children)
            ]
            cells.append(GridCell(
                row, column, end_row, end_column, join_lines(own, box), _is_bold(own),
                children=[child.grid for child in children], box=box,
            ))
        filled = [cell for cell in cells if cell.text or cell.children]
        if len({cell.row for cell in filled}) < 2 or len({cell.column for cell in filled}) < 2:
            continue
        found = [table for table in found if table not in attached]
        found.append(PdfTable(bounds, Grid(rows, columns, cells)))
    return found


def _aligned_grid(chars: list[dict]) -> Grid | None:
    """반복되는 열 시작점이 있는 무선 표의 칸 후보."""
    rows = [runs for line in _lines(chars) if (runs := _line_runs(line))]
    if len(rows) < 3:
        return None
    anchors = _coordinates(run[0]["x0"] for row in rows for run in row)
    used = [[_index(anchors, run[0]["x0"]) for run in row] for row in rows]
    counts = Counter(column for row in used for column in row)
    if len(anchors) < 2 or any(count < 2 for count in counts.values()):
        return None
    if sum(len(row) == len(anchors) for row in used) * 2 < len(rows):
        return None
    # 완전한 반복 정렬이 있어도 한 셀 안의 줄바꿈은 나뉠 수 있다.
    # 원문 누락 또는 일관되게 합쳐진 열을 복구하는 경우에 채택한다.
    return Grid(len(rows), len(anchors), [
        GridCell(r, c, r + 1, c + 1, " ".join(w["text"] for w in run), _is_bold(run), box=bounds(run))
        for r, (row, columns) in enumerate(zip(rows, used))
        for c, run in zip(columns, row)
    ])


# 원본과 추출 결과의 글자 빈도를 비교해 빠진 글자와 추가된 글자의 수를 센다.
def _coverage(grid: Grid, original: Counter) -> tuple[int, int]:
    extracted = Counter(c for text in grid_texts(grid) for c in text if not c.isspace())
    return sum((original - extracted).values()), sum((extracted - original).values())


# 각 셀이 격자에서 차지하는 시작과 끝 좌표를 모은다.
def _spans(grid: Grid) -> set[tuple[int, int, int, int]]:
    return {(c.row, c.column, c.end_row, c.end_column) for c in grid.cells}


def _rebuild_matching_grid(grid: Grid, candidate: Grid, box: Box, chars: list[dict]) -> Grid | None:
    """Use matching model cell boundaries without clipping text at the model's outer edges."""
    if (
        (grid.rows, grid.columns) != (candidate.rows, candidate.columns)
        or _spans(grid) != _spans(candidate)
        or len(grid.cells) != len(candidate.cells)
        or any(cell.children for cell in grid.cells)
        or any(cell.children or cell.box is None for cell in candidate.cells)
    ):
        return None

    cells = []
    existing = {(cell.row, cell.column): cell for cell in grid.cells}
    if len(existing) != len(grid.cells):
        return None
    for cell in candidate.cells:
        left, top, right, bottom = cell.box
        area = (
            box[0] if cell.column == 0 else left,
            box[1] if cell.row == 0 else top,
            box[2] if cell.end_column == grid.columns else right,
            box[3] if cell.end_row == grid.rows else bottom,
        )
        if area[0] >= area[2] or area[1] >= area[3]:
            return None
        cells.append(replace(existing[cell.row, cell.column], box=area))

    assigned: list[list[dict]] = [[] for cell in cells]
    for char in chars:
        point = center(char)
        owners = [i for i, cell in enumerate(cells) if contains(cell.box, point)]
        if len(owners) == 1:
            assigned[owners[0]].append(char)
    for cell, own in zip(cells, assigned):
        cell.text = join_lines(own, cell.box)
        cell.bold = _is_bold(own)
    return replace(grid, cells=cells)


def repair_pdf_grid(
    grid: Grid, page, box: Box, chars: list[dict],
    model_tables: Callable[[], list[PdfTable]] | None = None,
) -> Grid:
    """원본에 구조 근거가 있는 경우에만 Docling의 표를 보완한다."""
    inside = [c for c in chars if contains(box, center(c))]
    original = Counter(c["text"] for c in inside if not c["text"].isspace())
    if not original:
        return grid
    current = _coverage(grid, original)
    aligned = _aligned_grid(inside)
    spans = _spans(grid)
    suspect = (
        current != (0, 0) or len(spans) != len(grid.cells)
        or grid.rows <= 1 or grid.columns <= 1
        or len(spans) != grid.rows * grid.columns
        or any(not c.text or len(c.text.splitlines()) > 1 for c in grid.cells)
        or (aligned is not None and aligned.columns != grid.columns)
    )
    if not suspect:
        return grid
    for table in read_pdf_tables(page, chars, box):
        if _area(table.box) < 0.75 * _area(box) or not contains(table.box, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)):
            continue
        candidate = table.grid
        score = _coverage(candidate, original)
        if score[0] <= current[0] and score[1] <= current[1] and (
            score != current or _spans(candidate) != spans or any(c.children for c in candidate.cells)
        ):
            if candidate.rows == grid.rows:
                candidate.header_hint = grid.header_hint
            return candidate
    if aligned:
        score = _coverage(aligned, original)
        complete_alignment = len(aligned.cells) == aligned.rows * aligned.columns
        if score[0] <= current[0] and score[1] <= current[1] and (score != current or (
            complete_alignment and grid.rows == aligned.rows and grid.columns < aligned.columns
        )):
            if aligned.rows == grid.rows:
                aligned.header_hint = grid.header_hint
            return aligned
    if model_tables:
        for table in model_tables():
            if not mostly_same(box, table.box):
                continue
            candidate = table.grid
            rebuilt = _rebuild_matching_grid(grid, candidate, box, inside)
            if rebuilt is not None:
                missing, extra = _coverage(rebuilt, original)
                if missing <= current[0] and extra <= current[1] and (missing, extra) != current:
                    return rebuilt
            score = _coverage(candidate, original)
            structural_loss = (
                grid.rows <= 1 or grid.columns <= 1 or len(spans) != len(grid.cells)
                or (aligned is not None and grid.columns != aligned.columns == candidate.columns)
                or any(cell.children for cell in candidate.cells)
            )
            if score[0] <= current[0] and score[1] <= current[1] and (
                score != current or (structural_loss and _spans(candidate) != spans)
            ):
                if candidate.rows == grid.rows:
                    candidate.header_hint = grid.header_hint
                return candidate
    return grid
