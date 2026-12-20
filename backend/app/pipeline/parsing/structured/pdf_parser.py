"""PDF 파서: Docling으로 본문과 표를 읽고, 원본 글자 좌표로 표를 보완한다.

Docling 분석이 실패하면 원본 좌표만으로 다시 읽는다. 표 해석은 table_grid.py 한 곳에서 한다.
텍스트와 표만 읽고 그림과 보이지 않는 글자는 버린다. 스캔 PDF는 제출 대상이 아니므로 OCR을 쓰지 않는다.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict, deque
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from itertools import count, pairwise
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Lock

from docling.datamodel.base_models import ConversionStatus, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling_core.types.doc import (
    DocItemLabel,  # 문서 항목의 종류를 나타내는 라벨
    ListGroup,  # 목록 컨테이너
    ListItem,  # 목록 항목
    SectionHeaderItem,  # 섹션 제목 항목
    TableItem,  # 표 항목
    TextItem,  # 일반 텍스트 항목
    TitleItem,  # 제목 항목
)
from docling_core.types.doc.common.content_layer import ContentLayer
from pypdfium2 import PdfDocument, raw

from app.pipeline.models import Block, BlockKind, Location

from .base import FormatParser, ParseError
from .pdf_tables import (
    PdfTable,
    _aligned_grid,
    _coverage,
    _line_runs,
    _lines,
    bounds,
    box_contains,
    boxes_overlap,
    center,
    chars_in,
    contains,
    find_missing_pdf_tables,
    grid_from_docling,
    has_unclaimed_table_text,
    join_lines,
    mark_grid,
    mark_text,
    mostly_same,
    page_chars,
    read_camelot_tables,
    read_pdf_tables,
    remove_hidden_text,
    reorder_by_position,
    repair_pdf_grid,
    restore_cell_text,
)
from .table_grid import (
    Grid,
    _paged_table_blocks,
    _Previous,
    data_pattern,
    grid_texts,
    is_caption,
    plain,
)

logger = logging.getLogger(__name__)

# 본문(BODY) 레이어만 읽는다.
#   FURNITURE  : 머리글/바닥글, 페이지 번호  → 노이즈
#   BACKGROUND : 워터마크                    → 노이즈
#   INVISIBLE  : 숨김 텍스트                 → 읽으면 안 됨 (프롬프트 인젝션 위험)
#   NOTES      : 발표자 노트, 교정 메모 등   → 본문이 아님
_BODY_ONLY = {ContentLayer.BODY}

# 텍스트 항목이어도 본문 문단으로 쓰지 않을 라벨.
# (레이어로 거르지 못한 경우를 대비한 이중 안전장치)
_SKIP_LABELS = {
    DocItemLabel.PAGE_HEADER,
    DocItemLabel.PAGE_FOOTER,
}


# ───────────────────────── 보조 함수 ─────────────────────────

def _update_heading_stack(stack: list[str], title_depth: int, level: int, text: str) -> list[str]:
    """섹션 제목을 만났을 때 제목 경로(스택)를 갱신해서 돌려준다.

    예) 스택 ["1장", "1.1절"] 에서 level=2 제목 "1.2절"을 만나면 → ["1장", "1.2절"]
        같은 단계 이상(깊은) 제목은 밀려나고, 상위 제목은 유지된다.

    title_depth : 문서 제목(Title)이 스택 맨 앞에 차지하는 칸 수 (0 또는 1).
                  문서 제목은 섹션 제목보다 항상 위 단계이므로 보존한다.
    level       : Docling의 섹션 제목 단계. 1이 최상위.
    """
    keep = title_depth + max(level, 1) - 1      # 유지할 상위 제목 개수
    return stack[:keep] + [text]


# 문장 비교에 쓸 수 있도록 공백을 모두 제거한다.
def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _looks_like_pdf_heading(text, box, size, baseline, below):
    """PDF 본문보다 크고 다음 내용과 분리된 짧은 줄을 제목 후보로 본다."""
    return (
        bool(text) and len(text) <= 100 and not text.endswith((".", "다."))
        and not is_caption(text) and size >= 1.3 * baseline
        and below[1] - box[3] >= 0.35 * size
        and min(box[2], below[2]) > max(box[0], below[0])
    )


def _pdf_visual_headings(items, placed, chars, claimed):
    """Promote isolated, larger text outside tables when its layout supports a heading."""
    pages = defaultdict(list)
    repeated = defaultdict(set)
    for item in items:
        position = placed.get(item.self_ref)
        if position is None:
            continue
        page, box = position
        if isinstance(item, TableItem):
            pages[page].append((item, box, 0))
        elif isinstance(item, TextItem) and not any(boxes_overlap(box, area) for area in claimed[page]):
            sizes = [c["size"] for c in chars[page - 1] if not c["text"].isspace() and contains(box, center(c))]
            if sizes:
                pages[page].append((item, box, median(sizes)))
                repeated[_squash(item.text), round(box[0] / 12), round(box[1] / 12)].add(page)

    headings = set()
    for page, entries in pages.items():
        entries.sort(key=lambda entry: entry[1][1])
        sizes = [char["size"] for char in chars[page - 1] if not char["text"].isspace()]
        if not sizes:
            continue
        baseline = median(sizes)
        for (item, box, size), (_, below, _) in pairwise(entries):
            if not isinstance(item, TextItem) or isinstance(item, (ListItem, TitleItem, SectionHeaderItem)):
                continue
            text = item.text.strip()
            if (
                item.label in _SKIP_LABELS or not _looks_like_pdf_heading(text, box, size, baseline, below)
                or len(repeated[_squash(text), round(box[0] / 12), round(box[1] / 12)]) > 1
            ):
                continue
            headings.add(item.self_ref)
    return headings


# 표 캡션이 여러 조각이면 빈 조각을 빼고 줄바꿈으로 이어 붙인다.
def _caption_text(table: TableItem, doc) -> str:
    return "\n".join(
        caption.text.strip()
        for ref in table.captions
        if isinstance(caption := ref.resolve(doc), TextItem)
        and caption.content_layer in _BODY_ONLY and caption.text.strip()
    )


def _item_box(item, doc) -> tuple[int, tuple[float, float, float, float]] | None:
    """PDF 항목의 (페이지, 왼쪽 위 기준 상자)."""
    if not getattr(item, "prov", None) or item.prov[0].page_no not in doc.pages:
        return None
    page = item.prov[0].page_no
    box = item.prov[0].bbox.to_top_left_origin(doc.pages[page].size.height)
    return page, (box.l, box.t, box.r, box.b)


# 쪽 나눔·줄바꿈 위치만 달라진 같은 PDF를 같게 읽도록, Docling이 둘로 나눈 제목·문단을 다시 잇는다.
# (쪽 나눔이 바뀌면 같은 문장이 한 문단 또는 두 문단으로 읽혀 diff에 가짜 삭제·수정이 생겼다)
_SENTENCE_END = re.compile(r"(다|[.!?。:;])$")
_NUMBERED = re.compile(r"^\d+[.)]")
_PAGE_EDGE = 0.25       # 쪽 넘김으로 보는 위치: 앞 조각은 아래쪽 25%, 뒤 조각은 위쪽 25% 안
_SAME_LEFT = 8          # 같은 줄 시작으로 보는 왼쪽 끝 차이 (pt)
_FULL_LINE = 0.7        # 줄이 꽉 차서 넘어간 것으로 보는 마지막 줄 길이 (본문 폭 대비). 도식 속 짧은 라벨은 잇지 않는다
_MIN_LINE_CHARS = 25    # 본문 줄로 보는 최소 길이 (글자 크기 × 이 값). 도식 맨 오른쪽 열의 라벨처럼 쪽 끝에 닿은 짧은 줄을 거른다


def _continues_title(previous: tuple[float, ...], box: tuple[float, ...], previous_text: str, text: str) -> bool:
    """첫 쪽 문서 제목 바로 아래 줄이 같은 제목의 둘째 줄인지 (왼쪽 또는 가운데가 같고 한 줄 간격 이내)."""
    if _NUMBERED.match(previous_text.strip()) or _NUMBERED.match(text.strip()):
        return False
    line = box[3] - box[1]
    aligned = abs(box[0] - previous[0]) <= 4 or abs((box[0] + box[2]) - (previous[0] + previous[2])) / 2 <= 4
    return aligned and 0 <= box[1] - previous[3] <= 0.9 * line


def _continues_paragraph(
    previous_text: str,
    previous: tuple[int, tuple[float, ...]],
    current: tuple[int, tuple[float, ...]],
    *,
    line: float,
    last_line_right: float,
    text_right: dict[int, float],
    page_heights: dict[int, float],
) -> bool:
    """앞 문단이 문장 중간에서 끊기고(마지막 줄이 꽉 참), 이 조각이 바로 다음 줄이나 다음 쪽 첫머리에서 이어지는지.
    text_right: 쪽 → 그 쪽 글자의 가장 오른쪽 끝. 앞 문단 왼쪽 끝부터 여기까지를 줄 폭으로 본다."""
    if not previous_text or _SENTENCE_END.search(previous_text.rstrip()):
        return False
    (page_a, a), (page_b, b) = previous, current
    if page_a not in page_heights or page_b not in page_heights or page_a not in text_right:
        return False
    width = last_line_right - a[0]
    if abs(a[0] - b[0]) > _SAME_LEFT or width < _FULL_LINE * (text_right[page_a] - a[0]) or width < _MIN_LINE_CHARS * line:
        return False
    if page_b == page_a:
        return 0 <= b[1] - a[3] <= line
    if page_b == page_a + 1:
        return a[3] >= (1 - _PAGE_EDGE) * page_heights[page_a] and b[1] <= _PAGE_EDGE * page_heights[page_b]
    return False


def _unclaimed_alignment(chars, claimed):
    """Find separate runs of aligned source text, without treating paragraphs as rows."""
    pending = []
    for line in _lines(chars):
        top = min(c["top"] for c in line)
        bottom = max(c["bottom"] for c in line)
        occupied = any(contains(box, center(c)) for box in claimed for c in line)
        eligible = not occupied and len(_line_runs(line)) >= 2
        if pending and (not eligible or top - pending[-1][1] > max(16, median(h for _, _, h in pending) * 2)):
            yield pending
            pending = []
        if eligible:
            pending.append((line, bottom, bottom - top))
    if pending:
        yield pending


# 기본 탐색으로 놓친 정렬 표까지 찾아 PDF의 표 후보 목록을 만든다.
def find_tables(page, chars, known, captions, *, include_header_only=False, previous=()):
    found = find_missing_pdf_tables(
        page, chars, known, captions, include_header_only=include_header_only, previous=previous,
    )
    claimed = [*known, *(table.box for table in found)]
    for segment in _unclaimed_alignment(chars, claimed):
        region = [char for line, _, _ in segment for char in line]
        grid = _aligned_grid(region)
        if grid is None or len(grid.cells) < grid.rows * grid.columns * 0.75:
            continue
        values = [cell.text for cell in grid.cells if cell.row > 0]
        # shortcut: two prose columns can share alignment; require compact or data-like cells.
        if not any(data_pattern(value) is not None for value in values) and median(map(len, values)) > 24:
            continue
        box = bounds(region)
        if not any(boxes_overlap(box, previous) for previous in claimed):
            found.append(PdfTable(box, grid))
            claimed.append(box)
    return found


# 선으로 그린 중첩 표 구조가 더 정확하면 채택하고, 아니면 기본 보완을 적용한다.
def repair_grid(grid, page, box, chars, model_tables):
    # A flat Docling grid can cover all text while still losing the table hierarchy.
    original = Counter(c["text"] for c in chars if contains(box, center(c)) and not c["text"].isspace())
    current = _coverage(grid, original)
    height = page.get_height()
    ruled = ()
    for path in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]):
        left, bottom, right, top = path.get_bounds()
        if max(right - left, top - bottom) >= 12 and (
            box[0] + 2 < left <= right < box[2] - 2
            and box[1] + 2 < height - top <= height - bottom < box[3] - 2
        ):
            ruled = read_pdf_tables(page, chars, box)
            break
    for candidate in ruled:
        if not any(cell.children for cell in candidate.grid.cells):
            continue
        if not mostly_same(box, candidate.box):
            continue
        missing, extra = _coverage(candidate.grid, original)
        if missing <= current[0] and extra <= current[1]:
            return candidate.grid
    return repair_pdf_grid(grid, page, box, chars, model_tables)


def _native_blocks(path, warnings):
    """Keep text and geometric tables available when layout models fail."""
    blocks, sequence = [], count()
    previous_table = None
    previous_boxes = []
    heading_stack, title_depth = [], 0
    with PdfDocument(path) as pdf:
        for number in range(1, len(pdf) + 1):
            location = Location(page=number)
            with closing(pdf[number - 1]) as page:
                chars = page_chars(page)
                if not chars:
                    warnings.append(f"텍스트 레이어가 없는 페이지: {number}")
                    continue
                lines = []
                for line in _lines(chars):
                    box = bounds(line)
                    lines.append((box, join_lines(line, box), line))
                captions = [box for box, text, _ in lines if is_caption(text)]
                tables = find_tables(page, chars, [], captions, include_header_only=True, previous=previous_boxes)
                previous_boxes = [table.box for table in tables]
                page_center = page.get_width() / 2
            entries = []
            for box, text, line in lines:
                if is_caption(text):
                    targets = [
                        table for table in tables if not table.grid.title
                        and 0 <= table.box[1] - box[3] <= 24
                        and min(box[2], table.box[2]) > max(box[0], table.box[0])
                    ]
                    if targets:
                        min(targets, key=lambda table: table.box[1]).grid.title = text
                        continue
                kept = [c for c in line if not any(contains(table.box, center(c)) for table in tables)]
                if kept and (text := join_lines(kept, box)):
                    sizes = [c["size"] for c in kept if not c["text"].isspace()]
                    entries.append((box, text, median(sizes) if sizes else 0, None))
            # Allocate indices in reading order, including tables nested inside each entry.
            entries.extend((table.box, "", 0, table.grid) for table in tables)
            entries.sort(key=lambda entry: (entry[0][1], entry[0][0]))
            baseline = median(c["size"] for c in chars)
            if number == 1:
                # 첫 페이지의 가운데 정렬된 문서 제목은 여러 줄이어도 한 제목으로 읽는다.
                while len(entries) > 2:
                    (top, title, size, grid), (below, line, line_size, below_grid) = entries[:2]
                    combined_box = (min(top[0], below[0]), top[1], max(top[2], below[2]), below[3])
                    combined_title = f"{title} {line}"
                    if (
                        grid is not None or below_grid is not None
                        or not _looks_like_pdf_heading(combined_title, combined_box, size, baseline, entries[2][0])
                        or abs(size - line_size) > 0.1 * size
                        or not 0 <= below[1] - top[3] <= 0.9 * size
                        or any(abs((box[0] + box[2]) / 2 - page_center) > 0.4 * size for box in (top, below))
                        or re.match(r"^\d+[.)]", title) or re.match(r"^\d+[.)]", line)
                    ):
                        break
                    entries[:2] = [(combined_box, combined_title, size, None)]
            for index, (box, text, size, grid) in enumerate(entries):
                if grid is not None:
                    mark_grid(grid, box, chars)
                    found, previous_table = _paged_table_blocks(
                        grid, location, box, tuple(heading_stack), sequence.__next__,
                        previous_table, blocks,
                    )
                    blocks.extend(found)
                    continue
                kind = BlockKind.PARAGRAPH
                if (
                    index + 1 < len(entries) and not text.isdecimal()
                    and _looks_like_pdf_heading(text, box, size, baseline, entries[index + 1][0])
                ):
                    kind = BlockKind.HEADING
                    section = re.match(r"^(\d+(?:\.\d+)*)(?:[.)])?\s+\S", text)
                    if not blocks and section is None:
                        heading_stack, title_depth = [text], 1
                    else:
                        level = section[1].count(".") + 1 if section else 1
                        heading_stack = _update_heading_stack(heading_stack, title_depth, level, text)
                marked = mark_text(text, chars_in(box, chars))
                if kind == BlockKind.HEADING:
                    heading_stack = [marked if title == text else title for title in heading_stack]
                blocks.append(Block(kind, location, marked, heading_path=tuple(heading_stack)))
    return blocks


# 원본 좌표 방식으로 읽은 결과의 경고에 붙는다. Docling 결과와는 문단을 다르게 나눠 서로 비교하면 안 된다.
_NATIVE_NOTE = "PDF 원본 좌표 방식으로 읽었습니다."
# Docling은 페이지를 통째로 그림으로 만들어 긴 변이 이보다 크면(A0=3370pt) 메모리가 수 GB까지 는다.
_MAX_DOCLING_SIDE = 3500


def read_natively(document) -> bool:
    """Docling 대신 원본 좌표 방식으로 읽은 PDF 결과인지 확인한다."""
    return any(warning.endswith(_NATIVE_NOTE) for warning in document.warnings)


def _oversized(path: str) -> bool:
    with PdfDocument(path) as pdf:
        return any(max(pdf.get_page_size(index)) > _MAX_DOCLING_SIDE for index in range(len(pdf)))


# 변환기와 PDFium은 여러 스레드가 동시에 쓰지 않게 한다.
_PDF_LOCK = Lock()


# 변환기는 모델을 불러와 무겁고, 새로 만들 때마다 메모리와 스레드가 남아 프로세스에서 하나만 만든다.
@lru_cache(maxsize=1)
def _converter() -> DocumentConverter:
    return DocumentConverter(format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_options=PdfPipelineOptions(do_ocr=False)),
    })


def _table_captions(doc, items):
    # 표 제목: Docling이 연결한 캡션, 또는 표 바로 앞의 '표 N …' 줄
    captions: dict[str, str] = {}
    skipped: set[str] = {
        ref.cref for table in doc.tables if table.content_layer in _BODY_ONLY for ref in table.captions
    }
    for previous, item in pairwise(items):
        if not isinstance(item, TableItem) or not isinstance(previous, TextItem):
            continue
        if not isinstance(previous, ListItem) and is_caption(previous.text) and not item.captions:
            captions[item.self_ref] = previous.text.strip()
            skipped.add(previous.self_ref)

    return captions, skipped


class PdfParser(FormatParser):
    """Use native PDF characters with Docling layout and geometric table recovery."""

    name = "new2-pdf"
    extensions = ("pdf",)
    _package = "docling"

    def __init__(self, *, native: bool = False):
        self._native = native      # 비교 상대가 원본 좌표 방식이면 같은 방식으로 맞춰 읽는다.

    # Docling 분석이 실패하면 PDF의 원본 글자 좌표를 사용해 다시 추출한다.
    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        # shortcut: PDF는 프로세스에서 한 번에 하나만 읽는다. 대기가 길어지면 워커 프로세스를 늘린다.
        with _PDF_LOCK:
            if self._native or _oversized(path):
                warnings.append(f"Docling을 쓰지 않고 {_NATIVE_NOTE}")
                return _native_blocks(path, warnings)
            try:
                return self._read_docling(path, warnings)
            except Exception as exc:
                logger.exception("Docling PDF 분석 실패: %s", path)
                warnings.append(f"Docling PDF 분석 실패 ({type(exc).__name__}). {_NATIVE_NOTE}")
                return _native_blocks(path, warnings)

    def _read_docling(self, path: str, warnings: list[str]) -> list[Block]:
        """보이지 않는 글자를 뺀 PDF를 Docling의 읽기 순서로 Block으로 만든다."""
        with TemporaryDirectory() as folder:
            cleaned = str(Path(folder) / "visible.pdf")
            hidden, complete = remove_hidden_text(path, cleaned)
            if hidden:
                warnings.append(f"보이지 않는 글자 {hidden}개는 읽지 않음")
                if not complete:    # 남은 숨긴 글자가 섞일 수 있으면 Docling에 넘기지 않는다.
                    raise ParseError("PDF의 숨긴 글자를 제거할 수 없음")
                path = cleaned
            result = _converter().convert(path, raises_on_error=True)
            # 일부 페이지만 성공한 경우: 예외는 아니지만 결과가 불완전하므로 알린다.
            if result.status == ConversionStatus.PARTIAL_SUCCESS:
                warnings.append("일부 페이지/요소 변환 실패 (partial_success)")
            elif result.status != ConversionStatus.SUCCESS:
                raise ParseError(f"Docling 변환 상태 이상: {result.status}")
            with PdfDocument(path) as pdf:
                chars = [page_chars(page) for page in pdf]
                empty = [str(number) for number, found in enumerate(chars, start=1) if not found]
                if empty:
                    warnings.append(f"글자가 없는 페이지 (스캔 이미지 의심): {', '.join(empty)}")
                return self._walk(path, result.document, pdf, chars, warnings)

    # Docling 항목을 읽는 순서대로 돌며 누락 표를 보완하고 블록으로 바꾼다.
    def _walk(self, path: str, doc, pdf, pdf_chars, warnings: list[str]) -> list[Block]:
        items = [item for item, _depth in doc.iterate_items(included_content_layers=_BODY_ONLY)]
        blocks: list[Block] = []
        heading_stack: list[str] = []    # 현재 위치의 제목 경로
        title_depth = 0                  # 문서 제목(Title)이 스택에서 차지하는 칸 수
        sequence = count()               # 표 번호

        # 다음 표에 쓸 위치 번호를 반환한다.
        def next_index() -> int:
            return next(sequence)

        captions, skipped = _table_captions(doc, items)

        previous_table: _Previous | None = None
        recovered = {}
        model_results: dict[int, list[PdfTable]] = {}
        model_failed = False

        # 페이지별 Camelot 표 분석 결과를 재사용하고 분석 실패를 경고에 기록한다.
        def model_tables(page: int) -> list[PdfTable]:
            nonlocal model_failed
            if page not in model_results and not model_failed:
                try:
                    model_results[page] = read_camelot_tables(
                        path, page, doc.pages[page].size.height, pdf_chars[page - 1],
                    )
                except Exception:
                    model_failed = True
                    logger.exception("PDF Camelot 표 구조 분석 실패 (page=%s)", page)
                    warnings.append(f"PDF Camelot 표 구조 분석 실패 (page={page})")
            return model_results.get(page, [])

        known = defaultdict(list)
        caption_boxes = defaultdict(list)
        emitted_tables: defaultdict[int, list] = defaultdict(list)    # 쪽 → [(상자, 표 글자)] 이미 낸 Docling 표
        placed_items = {item.self_ref: _item_box(item, doc) for item in items}
        for item in items:
            placed = placed_items[item.self_ref]
            if placed is None:
                continue
            page, box = placed
            if isinstance(item, TableItem):
                known[page].append(box)
            elif isinstance(item, TextItem) and item.self_ref not in skipped and is_caption(item.text):
                caption_boxes[page].append(box)
        for page, chars in enumerate(pdf_chars, start=1):
            try:
                with closing(pdf[page - 1]) as pdf_page:
                    before = [*known[page - 1], *(table.box for table in recovered.get(page - 1, ()))]
                    tables = find_tables(pdf_page, chars, known[page], caption_boxes[page], previous=before)
            except Exception:
                logger.exception("PDF 누락 표 탐색 실패 (page=%s)", page)
                warnings.append(f"PDF 누락 표 탐색 실패 (page={page})")
                tables = []
            claimed = [*known[page], *(table.box for table in tables)]
            if page in doc.pages and has_unclaimed_table_text(chars, claimed):
                for table in model_tables(page):
                    if not any(boxes_overlap(table.box, box) for box in claimed):
                        tables.append(table)
                        claimed.append(table.box)
            if tables:
                recovered[page] = sorted(tables, key=lambda table: (table.box[1], table.box[0]))
        for page, tables in recovered.items():
            known[page].extend(table.box for table in tables)
        pdf_headings = _pdf_visual_headings(items, placed_items, pdf_chars, known)
        pending = deque((page, table) for page, tables in recovered.items() for table in tables)
        page_heights = {number: page.size.height for number, page in doc.pages.items()}
        text_right = {
            number: max(c["x1"] for c in chars if not c["text"].isspace())
            for number, chars in enumerate(pdf_chars, start=1) if any(not c["text"].isspace() for c in chars)
        }
        last_text: tuple[int, int, tuple[float, float, float, float]] | None = None  # (낸 직후 블록 수, 쪽, 상자)

        # PDF 표를 블록으로 추가하고 다음 표가 이어지는지 판단할 정보를 저장한다.
        def emit_pdf_grid(grid: Grid, page: int, box, heading: tuple[str, ...]) -> None:
            nonlocal previous_table
            mark_grid(grid, box, pdf_chars[page - 1])
            table, previous_table = _paged_table_blocks(
                grid, Location(page=page), box, heading, next_index, previous_table, blocks,
            )
            blocks.extend(table)

        for item in items:
            if item.self_ref in skipped:
                continue
            page = item.prov[0].page_no if getattr(item, "prov", None) else None
            path_now = tuple(heading_stack)           # 이 블록이 속한 제목 경로 (불변 tuple)

            placed = placed_items.get(item.self_ref)
            if placed:
                number, box = placed
                if isinstance(item, TextItem) and is_caption(item.text) and pending:
                    target_page, target = pending[0]
                    if target_page == number and 0 <= target.box[1] - box[3] <= 24:  # noqa: SIM102 (조건 단계를 나눠 두는 편이 읽기 쉽다)
                        if min(box[2], target.box[2]) > max(box[0], target.box[0]):
                            target.grid.title = item.text.strip()     # 표시는 표를 낼 때 단다
                            continue
                while pending and (pending[0][0], pending[0][1].box[1]) <= (number, box[1]):
                    recovered_page, table = pending.popleft()
                    emit_pdf_grid(table.grid, recovered_page, table.box, path_now)
                if isinstance(item, TextItem) and (content := _squash(item.text)) and any(
                    box_contains(table_box, box) and content in table_text()
                    for table_box, table_text in (
                        *((table.box, lambda table=table: _squash(plain(" ".join(grid_texts(table.grid)))))
                          for table in recovered.get(number, ())),
                        *emitted_tables.get(number, ()),
                    )
                ):
                    continue    # 표로 이미 낸 글자 (Docling이 표 안 글자를 따로 한 번 더 주는 경우)

            location = Location(page=page)

            # ── 표 ──
            if isinstance(item, TableItem):
                if placed:
                    number, box = placed
                    chars = pdf_chars[number - 1]
                    with closing(pdf[number - 1]) as pdf_page:
                        grid = grid_from_docling(item, pdf_page, chars)
                        try:
                            grid = repair_grid(grid, pdf_page, box, chars, lambda: model_tables(number))  # noqa: B023 (같은 반복 안에서 바로 호출된다)
                        except Exception:
                            logger.exception("PDF 표 구조 보완 실패 (page=%s)", number)
                            warnings.append(f"PDF 표 구조 보완 실패 (page={number})")
                    grid.title = _caption_text(item, doc) or captions.get(item.self_ref, "")
                    unresolved = restore_cell_text(grid, box, chars)
                    emit_pdf_grid(grid, number, box, path_now)
                    table_text = _squash(plain(" ".join(grid_texts(grid))))
                    emitted_tables[number].append((box, lambda text=table_text: text))
                    if unresolved:
                        warnings.append(f"표 셀에 배정하지 못한 단어를 별도 문단으로 남김 (page={number}): {len(unresolved)}개")
                        blocks.append(Block(
                            BlockKind.PARAGRAPH, Location(page=number),
                            mark_text(" ".join(word["text"] for word in unresolved), chars_in(box, chars)),
                            heading_path=path_now,
                        ))
                continue

            if not isinstance(item, TextItem) or not item.text.strip():
                continue        # 그림(PictureItem) 등은 의도적으로 무시한다.

            text = item.text
            if placed:
                inside = chars_in(placed[1], pdf_chars[placed[0] - 1])
                # 글자 그리는 순서가 화면과 다른 PDF: 같은 글자면 화면 위치 순서로 다시 쓴다
                text = mark_text(reorder_by_position(text, inside, placed[1]), inside)

            inferred_heading = item.self_ref in pdf_headings
            is_heading = (
                isinstance(item, (TitleItem, SectionHeaderItem)) or item.label == DocItemLabel.TITLE or inferred_heading
            )
            # 바로 앞에 낸 글 블록과 사이에 다른 블록(표 등)이 없을 때만 잇는다
            adjacent = placed is not None and last_text is not None and last_text[0] == len(blocks)

            # ── 두 줄 문서 제목 잇기 ── 문서 첫 블록(첫 쪽 제목) 바로 아래 붙은 제목 줄.
            # Docling은 첫 제목을 문서 제목이 아닌 섹션 제목으로 줄 때도 있어 title_depth는 보지 않는다
            if (
                adjacent and is_heading and len(blocks) == 1
                and blocks[0].kind == BlockKind.HEADING and last_text[1] == placed[0] == 1
                and _continues_title(last_text[2], placed[1], plain(blocks[0].text), plain(text))
            ):
                merged = f"{blocks[0].text} {text}"
                heading_stack = [merged]
                blocks[0] = replace(blocks[0], text=merged, heading_path=(merged,))
                a, b = last_text[2], placed[1]
                last_text = (len(blocks), 1, (min(a[0], b[0]), a[1], max(a[2], b[2]), b[3]))
                continue

            # ── 끊긴 문단 잇기 ── 문장 중간에서 줄·쪽이 바뀌어 둘로 나뉜 문단.
            # 글머리 기호가 없는데 '·'로 시작해 목록으로 읽힌 줄도 앞 문장의 이어지는 줄이다.
            fake_list = (
                isinstance(item, ListItem) and not (item.marker or "").strip() and plain(text).lstrip().startswith("·")
            )
            plain_paragraph = not is_heading and not isinstance(item, ListItem) and item.label not in _SKIP_LABELS
            if (
                adjacent and (plain_paragraph or fake_list)
                and blocks[-1].kind == BlockKind.PARAGRAPH and blocks[-1].heading_path == path_now
            ):
                sizes = [c["size"] for c in chars_in(placed[1], pdf_chars[placed[0] - 1]) if c.get("size")]
                line = median(sizes) if sizes else 10.0
                # 앞 문단 마지막 줄(상자 아래 끝 한 줄 높이 안 글자)의 오른쪽 끝
                previous_box = last_text[2]
                last_line = [
                    c for c in chars_in(previous_box, pdf_chars[last_text[1] - 1])
                    if not c["text"].isspace() and c["top"] >= previous_box[3] - line
                ]
                if last_line and _continues_paragraph(
                    plain(blocks[-1].text), (last_text[1], previous_box), placed,
                    line=line, last_line_right=max(c["x1"] for c in last_line),
                    text_right=text_right, page_heights=page_heights,
                ):
                    blocks[-1] = replace(blocks[-1], text=f"{blocks[-1].text} {text}")
                    last_text = (len(blocks), *placed)
                    continue

            # ── 문서 제목 ── (TitleItem은 TextItem의 하위 클래스이므로 먼저 검사)
            if isinstance(item, TitleItem) or item.label == DocItemLabel.TITLE or (inferred_heading and not blocks):
                heading_stack, title_depth = [text], 1
                blocks.append(Block(BlockKind.HEADING, location, text, heading_path=tuple(heading_stack)))
            # ── 섹션 제목 ──
            elif isinstance(item, SectionHeaderItem) or inferred_heading:
                level = item.level if isinstance(item, SectionHeaderItem) else 1
                heading_stack = _update_heading_stack(heading_stack, title_depth, level, text)
                # 제목 블록의 경로에는 "자기 자신"까지 포함한다.
                blocks.append(Block(BlockKind.HEADING, location, text, heading_path=tuple(heading_stack)))
            # ── 목록 항목 ──
            elif isinstance(item, ListItem):
                parent = item.parent.resolve(doc) if item.parent is not None else None
                list_id = parent.self_ref if isinstance(parent, ListGroup) else None
                blocks.append(Block(BlockKind.LIST_ITEM, location, text, heading_path=path_now, list_id=list_id))
            # ── 일반 텍스트 ──
            elif item.label not in _SKIP_LABELS:
                blocks.append(Block(BlockKind.PARAGRAPH, location, text, heading_path=path_now))
            last_text = (len(blocks), *placed) if placed else None

        for page, table in pending:
            emit_pdf_grid(table.grid, page, table.box, tuple(heading_stack))
        return blocks
