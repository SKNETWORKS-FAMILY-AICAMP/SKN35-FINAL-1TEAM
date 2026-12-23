"""마스킹된 파싱 결과를 임베딩 입력 예산에 맞춰 청크로 변환한다."""

# 타입 힌트 평가를 미뤄 선언 순서에 얽매이지 않게 한다.
from __future__ import annotations

# 표준 라이브러리로 경계 검색, 위치 비교, 해시 계산을 처리한다.
import re
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from difflib import SequenceMatcher
from itertools import pairwise

# 유니코드 문자 묶음을 찾고 모델별 토크나이저를 불러온다.
import regex

from app.pipeline.chunking.hashing import embedding_input_hash

# 프로젝트 공용 문서 모델과 문단 추적, 엔티티 추출, 정규화·마스킹 도구를 사용한다.
from app.pipeline.diff.diff import ParagraphRef, paragraph_refs
from app.pipeline.entities.extract import extract_entities, find_ids
from app.pipeline.models import BlockKind, Location, ParsedDocument
from app.pipeline.normalizing.mask import mask_document
from app.pipeline.normalizing.normalize import normalize_text
from app.safety.pii.detector import detect_pii
from app.safety.pii.masker import mask_pii
from app.safety.pii.models import PiiFinding, PiiType
from app.safety.pii.patterns import MASK_TOKEN

TARGET_TOKENS = 512  # 여러 문단·행을 한 청크에 묶는 목표
MAX_TOKENS = 1024  # 문단·행 하나를 유지할 수 있는 최종 임베딩 입력 상한

# 문자열을 받아 토큰 수를 반환하는 함수의 타입이다.
TokenCounter = Callable[[str], int]

# 문장부호 뒤 공백, 전각 문장부호, 일부 공백 없는 한국어 문장 경계를 찾는다.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|(?<=[。？！])\s*|(?<=[다요죠][.!?])(?=[가-힣])")

# 숫자 사이의 쉼표는 구·절 경계에서 제외한다.
_CLAUSE_END = re.compile(r"[;；]|(?<!\d)[,，]|[,，](?!\d)")

# 다른 항목을 가리키는 열을 찾아 자기 항목 ID 후보에서 제외한다.
_REFERENCE_COLUMN = re.compile(r"관련|참조|연관|대응|추적|출처|reference|related", re.IGNORECASE)

# 취소선은 내용까지 제거하고 red 태그는 태그만 제거한다.
_CHANGE_MARKUP = re.compile(r"~~.*?~~|</?red>", re.DOTALL)

# 표 앞 라벨 문단의 최대 길이와, 라벨이 아니라 문장으로 보는 끝맺음 ("…한다.", "…입니다", "…함.").
_LABEL_MAX_CHARS = 30
_LABEL_SENTENCE_END = re.compile(r"다\.?$|[.!?。]$")

# 이름 필드의 라벨을 정의한다.
_NAME_LABEL = r"(?:이름|성명|(?:고객|담당자|계약자)\s*(?:명|이름|성명))"

# 허용되는 한국어·영문 이름 형태를 정의한다.
_NAME_VALUE = r"(?:[가-힣]{2,5}|[A-Za-z]+(?:[ '-][A-Za-z]+){0,4})"

# 라벨 뒤 콜론이나 등호로 입력된 이름을 name 그룹으로 읽는다.
_LABELED_NAME = re.compile(rf"(?<!\w){_NAME_LABEL}\s*[:=]\s*(?P<name>{_NAME_VALUE})(?=$|[^\w])")

def document_input(text: str, heading: str | None = None) -> str:
    """마스킹된 청크 제목을 Gemma의 title 필드로 옮기고 본문은 한 번만 넣는다."""
    title = (heading or "").strip()
    if title and text.startswith(title + "\n"):
        body = text[len(title) + 1:]
        if body.strip():
            return f"title: {title} | text: {body}"
    return f"title: none | text: {text}"


@dataclass(frozen=True)
class ChunkSource:
    """청크 조각의 출처. span은 문단 또는 셀 안에서 센 [시작, 끝) 글자 범위."""
    # 블록 순서, 문단 해시, 동일 해시의 출현 순서로 출처 문단을 식별한다.
    order: int
    paragraph_hash: str
    occurrence: int
    # 문서상의 위치와 정규화·마스킹된 문자열에서의 시작 및 끝 오프셋을 보관한다.
    location: Location
    # 표의 행·열. 파싱된 블록 내부에서 0부터 센다.
    cell: tuple[int, int] | None = None
    masked_span: tuple[int, int] | None = None  # 마스킹된 블록 또는 셀 문자열 기준
    original_span: tuple[int, int] | None = None  # 마스킹 전 파싱 원문 기준

    def to_dict(self) -> dict:
        """document_chunk.metadata에 저장하는 모양. 값이 없는 항목은 뺀다."""
        data = asdict(self)
        data["location"] = {key: value for key, value in data["location"].items() if value is not None}
        return {key: value for key, value in data.items() if value is not None}


@dataclass(frozen=True)
class Chunk:
    # 청크의 버전 내 순번이다.
    chunk_idx: int  # 현재 청킹 결과 안의 순번
    # 제목과 본문을 합친 문자열, 문자열 해시, 본문 조각의 출처를 보관한다.
    text: str
    hash: str
    sources: tuple[ChunkSource, ...]
    token_count: int  # 문서 접두어를 포함한 모델 입력의 토큰 수
    heading: str | None = None  # 상위 제목 경로 (text 맨 앞에도 붙어 있다)


def _is_label(text: str) -> bool:
    """표 앞 라벨로 볼 짧은 한 줄 ("요청 항목", "오류·예외 처리:"). 문장으로 끝나면 본문이다."""
    return 0 < len(text) <= _LABEL_MAX_CHARS and "\n" not in text and not _LABEL_SENTENCE_END.search(text)


def _clean(text: str) -> str:
    # 변경 표시를 제거한 후 프로젝트 공용 규칙으로 정규화한다.
    return normalize_text(_CHANGE_MARKUP.sub("", text))


def _rows(
    ref: ParagraphRef, mask_text: Callable[[str, str], str]
) -> Iterator[list[tuple[tuple[int, int], str, str]]]:
    # 각 행에서 값이 남은 셀만 원래의 행·열 좌표와 함께 수집한다.
    for row_index, row in enumerate(ref.table_rows):
        cells = []
        for column_index, value in enumerate(row):
            # 원래 열 제목을 셀 값의 개인정보 탐지 문맥으로 사용한다.
            label = ref.table_columns[column_index] if column_index < len(ref.table_columns) else ""
            value = mask_text(value or "", label)
            if value:
                # 열 제목도 마스킹하고 빈 제목은 1부터 센 열 번호로 대체한다.
                label = mask_text(label, "") or f"열 {column_index + 1}"
                cells.append(((row_index, column_index), label, value))
        if cells:
            yield cells


def _parent_row_label(
    parent: ParagraphRef, document: ParsedDocument, address: str, row_number: int,
    mask_text: Callable[[str, str], str],
) -> str:
    block = document.blocks[parent.order]
    if block.table_cells:
        # 셀 주소는 원본 격자 기준이고, 행 번호는 파서가 투영한 번호일 수 있다.
        anchor = next((cell for cell in block.table_cells if cell.range.split(":")[0] == address), None)
        if anchor is not None:
            values = (
                mask_text(cell.value, " ".join(
                    block.table_columns[i] for i in cell.column_indexes if i < len(block.table_columns)
                ))
                for cell in block.table_cells if cell.row <= anchor.row <= cell.end_row
            )
            return " ".join(value for value in values if value)

    first = parent.location.table_row or parent.location.row
    if first is None or not 0 <= row_number - first < len(parent.table_rows):
        return ""
    row = parent.table_rows[row_number - first]
    values = (
        mask_text(value or "", parent.table_columns[i] if i < len(parent.table_columns) else "")
        for i, value in enumerate(row)
    )
    return " ".join(value for value in values if value)


def _name_pattern(document: ParsedDocument) -> re.Pattern[str] | None:
    # 본문과 제목 경로에서 이름 라벨이 붙은 값을 모은다.
    names = {
        match["name"]
        for block in document.blocks
        for text in (block.text, *block.heading_path)
        for match in _LABELED_NAME.finditer(_clean(text))
    }
    # 표의 이름 전용 열에서도 형식에 맞는 이름을 추가한다.
    names.update(
        name for block in document.blocks for row in block.table_rows
        for label, value in zip(block.table_columns, row, strict=False)
        if re.fullmatch(_NAME_LABEL, _clean(label))
        if re.fullmatch(_NAME_VALUE, name := _clean(value or ""))
    )
    if not names:
        return None
    # 정규식 특수문자를 이스케이프하고 긴 이름부터 검사한다.
    alternatives = "|".join(map(re.escape, sorted(names, key=lambda name: (-len(name), name))))
    # 단어 경계와 일부 한국어 조사를 허용하고 대괄호 토큰 안의 매칭을 피한다.
    return re.compile(rf"(?<![\w\[])({alternatives})(?=(?:은|는|이|가|을|를|의|에게)?(?:$|[^\w\]]))")


def _mapped_span(
    changes: list[tuple[str, int, int, int, int]], start: int, end: int
) -> tuple[int, int] | None:
    # 겹치는 변환 구간에서 동일 문자열은 해당 부분으로, 대체 문자열은 원래 범위 전체로 대응시킨다.
    ranges = [
        (left + max(0, start - first), right - max(0, last - end)) if tag == "equal" else (left, right)
        for tag, left, right, first, last in changes
        if first < end and last > start and first < last and left < right
    ]
    # 첫 구간의 시작부터 마지막 구간의 끝까지 원래 범위로 기록한다.
    return (ranges[0][0], ranges[-1][1]) if ranges else None


def _largest_fitting(ends: Sequence[int], fits: Callable[[int], bool], start: int = 0) -> int | None:
    # 먼저 근처 후보를 찾아 긴 문장의 나머지 전체가 반복해서 토큰화되지 않게 한다.
    low, step = start, 1
    while (probe := start + step - 1) < len(ends) and fits(ends[probe]):
        low = probe + 1
        step *= 2
    high = min(probe, len(ends))
    while low < high:
        mid = (low + high) // 2
        if fits(ends[mid]):
            low = mid + 1
        else:
            high = mid
    return ends[low - 1] if low > start else None


def _atomic_ends(value: str) -> Sequence[int]:
    # \X는 이모지와 결합 문자를 함께 유지한다.
    # 개인정보 마스킹 토큰 전체를 하나의 분할 단위로 취급한다.
    return array("Q", (match.end() for match in regex.finditer(rf"(?:{MASK_TOKEN.pattern})|\X", value)))


def _split_range(text: str, start: int, end: int, fits: Callable[[str], bool]) -> Iterator[tuple[int, int]]:
    """토큰 예산을 기준으로 구·절, 단어, 유니코드 문자 묶음 순으로 경계를 고른다."""
    # 분할 대상 구간 안의 후보 위치를 구·절, 단어, 문자 묶음별로 준비한다.
    value = text[start:end]
    clauses = array("Q", (match.end() for match in _CLAUSE_END.finditer(value)))
    boundaries = _atomic_ends(value)
    words = array("Q", (match.start() for match in re.finditer(r"\s+", value) if match.start()))
    offset = 0
    while offset < len(value):
        def fits_at(index: int, offset: int = offset) -> bool:
            return fits(value[offset:index].strip())

        cut = _largest_fitting(boundaries, fits_at, bisect_right(boundaries, offset))
        if cut is None:
            raise ValueError("청킹 상한에 분할할 수 없는 문자 또는 마스킹 토큰이 있습니다.")
        if cut < len(value):
            for candidates in (clauses, words):
                index = bisect_right(candidates, cut) - 1
                if index < 0:
                    continue
                boundary = candidates[index]
                atomic_index = bisect_left(boundaries, boundary)
                if offset < boundary and boundaries[atomic_index] == boundary and fits_at(boundary):
                    cut = boundary
                    break
        # 구간 시작 위치를 더해 입력 문자열 기준의 오프셋을 반환한다.
        yield start + offset, start + cut
        offset = cut


def _parent_context(
    location: Location, table_rows: dict, document: ParsedDocument, mask_text,
) -> list[str]:
    parts = []
    visited = {location.table_key}
    while location.parent_table_index is not None:
        address = (location.parent_table_cell or "").upper()
        match = re.fullmatch(r"[A-Z]+([1-9][0-9]*)", address)
        key = (*location.table_key[:3], location.parent_table_index)
        if match is None or key in visited:
            break
        visited.add(key)
        for parent in table_rows.get(key, ()):
            label = _parent_row_label(parent, document, address, int(match[1]), mask_text)
            if label:
                parts.append(label)
                location = parent.location
                break
        else:
            break
    return parts[::-1]


def _chunk_titles(document: ParsedDocument, refs: list[ParagraphRef], mask_text):
    # 항목 정의 블록을 미리 찾아 청크를 끊는 데 사용한다.
    item_starts = {
        entity.block_order for entity in extract_entities(document)
        if entity.role == "define" and not document.blocks[entity.block_order].kind.is_table
    }
    # 표 번호별로 처음 발견한 비어 있지 않은 제목을 저장한다.
    titles: dict[int, str] = {}
    for ref in refs:
        block = document.blocks[ref.order]
        if block.kind is BlockKind.TABLE_TITLE and block.table_number is not None and (title := mask_text(ref.text)):
            titles.setdefault(block.table_number, title)
    # 표 바로 앞의 짧은 라벨 문단("요청 항목", "오류·예외 처리")은 그 표의 제목으로 쓴다.
    # 따로 두면 본문 없는 청크가 되고, 표 청크는 무엇에 대한 표인지 잃는다.
    # 같은 절(시트·슬라이드·제목 경로)의 바로 다음 블록이 제목 없는 표일 때만. 항목 정의(ID로 시작하는 문단)는 그대로 둔다.
    labels: set[int] = set()
    for ref, following in pairwise(refs):
        block, table = document.blocks[ref.order], document.blocks[following.order]
        if (block.kind is BlockKind.PARAGRAPH and table.kind.is_table and table.table_number is not None
                and table.table_number not in titles and ref.order not in item_starts
                and (ref.location.sheet, ref.location.slide, ref.heading_path)
                == (following.location.sheet, following.location.slide, following.heading_path)
                and _is_label(text := mask_text(ref.text))):
            titles[table.table_number] = text.rstrip(":：").strip()
            labels.add(ref.order)
    return item_starts, titles, labels


def _parent_sections(document: ParsedDocument, all_refs: list[ParagraphRef]):
    # 본문이나 하위 제목이 있는 제목 경로를 시트와 슬라이드별로 찾는다.
    # 제목 블록의 경로는 자기 자신으로 끝나므로 상위까지만 센다.
    # 표지·개정 이력만 있는 제목도 빼야 해서 meta 문단까지 본다.
    parent_sections = {
        (ref.location.sheet, ref.location.slide, ref.heading_path[:depth])
        for ref in all_refs
        if document.blocks[ref.order].kind not in (BlockKind.TABLE_TITLE, BlockKind.TABLE_HEADER)
        for depth in range(1, len(ref.heading_path) + (document.blocks[ref.order].kind is not BlockKind.HEADING))
    }
    return parent_sections


def build_chunks(
    document: ParsedDocument,
    count_tokens: TokenCounter,
    *,
    mask_key: str,
    target: int = TARGET_TOKENS,
    max_tokens: int = MAX_TOKENS,
    sentence_overlap_tokens: int = 0,
    source_is_original: bool = False,
) -> list[Chunk]:
    """여러 조각은 target까지 묶고, 단일 문단·행은 max_tokens까지 유지한다.

    두 기준 모두 모델 프롬프트와 제목을 포함한 최종 입력의 토큰 수에 적용한다.
    """
    # 마스킹 키, 토큰 예산, 오버랩 값을 검증한다.
    if not mask_key:
        raise ValueError("개인정보 마스킹 키가 비어 있습니다.")
    if not 0 < target <= max_tokens:
        raise ValueError("토큰 목표·상한을 확인하세요.")
    if sentence_overlap_tokens < 0:
        raise ValueError("문장 오버랩 토큰 수는 음수일 수 없습니다.")

    # 기존 청크 경계를 되도록 보존하면서, 새 모델 입력도 예산 안에 들어오도록 한다.
    def count(text: str) -> int:
        return max(count_tokens(document_input(text)), count_tokens(document_input(text, heading)))

    # 현재 그룹의 제목과 본문을 줄바꿈으로 연결한다.
    def join(body: str) -> str:
        return "\n".join(part for part in (heading, body) if part)

    # 토큰 상한 충족 여부를 판단한다.
    def fits(body: str) -> bool:
        return count(join(body)) <= max_tokens

    # 마스킹 전 문자열의 위치를 복원할 수 있도록 진입 시점의 블록을 보관한다.
    original_blocks = document.blocks
    sheet_numbers = {
        sheet: index
        for index, sheet in enumerate(dict.fromkeys(
            block.location.sheet for block in original_blocks if block.location.sheet is not None
        ), start=1)
    }
    name_pattern = _name_pattern(document)

    # 문맥 기반 개인정보 탐지에 문서 안에서 수집한 이름 탐지를 더한다.
    def mask_text(text: str, context: str = "") -> str:
        text = _clean(text)
        findings = detect_pii(text, _clean(context))
        # 기존에 탐지한 범위와 겹치는 이름은 중복으로 추가하지 않는다.
        if name_pattern:
            findings.extend(
                PiiFinding(PiiType.NAME, match.start(), match.end())
                for match in name_pattern.finditer(text)
                if all(match.end() <= finding.start or match.start() >= finding.end for finding in findings)
            )
        return mask_pii(text, findings, mask_key)

    # 문서를 마스킹한 뒤 메타데이터가 아닌 문단 참조를 모은다.
    document, _ = mask_document(document, mask_key)
    all_refs = paragraph_refs(document)
    refs = [ref for ref in all_refs if not ref.meta]
    table_rows = {}
    for ref in refs:
        if document.blocks[ref.order].kind in (BlockKind.TABLE_ROW, BlockKind.TABLE_ROW_GROUP):
            table_rows.setdefault(ref.location.table_key, []).append(ref)

    item_starts, titles, labels = _chunk_titles(document, refs, mask_text)
    parent_sections = _parent_sections(document, all_refs)
    # 확정된 결과와 현재 그룹에서 모으는 조각을 별도로 보관한다.
    chunks: list[Chunk] = []
    heading = ""
    group = None
    pending: list[tuple[str, tuple[ChunkSource, ...]]] = []

    # 현재 그룹의 제목과 대기 조각을 합쳐 청크를 확정하고 대기 목록을 비운다.
    def flush() -> None:
        if pending:
            text = join("\n".join(value for value, _ in pending))
            # 확정 직전에 공통 상한을 다시 검사하고 조각 순서대로 출처를 모은다.
            encoded_input = document_input(text, heading)
            token_count = count_tokens(encoded_input)
            if token_count > max_tokens:
                raise ValueError("청크가 공통 토큰 상한을 초과했습니다.")
            sources = tuple(source for _, piece_sources in pending for source in piece_sources)
            chunks.append(Chunk(len(chunks), text, embedding_input_hash(encoded_input), sources, token_count,
                                heading or None))
            pending.clear()

    def append_piece(
        value: str,
        sources: tuple[ChunkSource, ...],
        sentence_tail: tuple[str, tuple[ChunkSource, ...]] | None = None,
    ) -> None:
        # 새 조각을 합치면 목표를 넘는 경우 기존 조각으로 청크를 먼저 확정한다.
        combined = "\n".join([*(text for text, _ in pending), value])
        if pending and count(join(combined)) > target:
            flush()
            # 이전 문장과 새 조각이 상한 안에 함께 들어가면 이전 문장을 먼저 넣는다.
            if sentence_tail and fits(f"{sentence_tail[0]}\n{value}"):
                pending.append(sentence_tail)
        pending.append((value, sources))

    # 파일명은 청크에 넣지 않는다. 파일명(예: _v2)이 바뀌어도 같은 내용의 청크가 같은 해시를 갖게 하려는 것이다.
    for ref in refs:
        block = document.blocks[ref.order]
        # 표 제목과 헤더, 표 제목으로 옮긴 라벨 문단은 단독 청크 본문에서 제외한다.
        if block.kind in (BlockKind.TABLE_HEADER, BlockKind.TABLE_TITLE) or ref.order in labels:
            continue
        path = ref.heading_path
        # 제목에 도달하면 청크를 확정하고 하위 본문에 포함될 상위 제목은 건너뛴다.
        if block.kind is BlockKind.HEADING:
            flush()
            group = None
            if (ref.location.sheet, ref.location.slide, path) in parent_sections:
                continue
            path = path[:-1]  # 본문 없는 제목은 본문으로 남기고, 접두어에는 상위 제목만 붙인다
        # 새 항목의 정의가 시작되면 앞에서 모은 조각을 확정한다.
        elif ref.order in item_starts:
            flush()
        # 목록 ID가 있으면 목록별로, 없으면 블록별로 그룹을 식별한다.
        list_key = None
        if block.kind is BlockKind.LIST_ITEM:
            list_key = ("list", block.list_id) if block.list_id is not None else ("item", ref.order)
        # 시트, 슬라이드, 제목 경로, 표 번호, 목록이 같은 조각을 같은 그룹으로 묶는다.
        key = (ref.location.sheet, ref.location.slide, path, block.table_number, list_key)
        if group != key:
            flush()
            group = key
            # 시트부터 표 제목까지 제목 접두어 후보를 순서대로 모은다.
            parts = [mask_text(ref.location.sheet or ""),
                     *(mask_text(title) for title in path),
                     *_parent_context(ref.location, table_rows, document, mask_text),
                     titles.get(block.table_number, "")]
            # 빈 제목과 앞서 나온 중복 제목을 제거한다.
            parts = [part for index, part in enumerate(parts) if part and part not in parts[:index]]
            heading = " > ".join(parts)
            # 매우 긴 제목은 출처에 남기고, 임베딩 접두어에서는 본문 공간을 확보한다.
            while len(parts) > 1 and count(heading) > target // 2:
                parts.pop(0)
                heading = " > ".join(parts)
            # 남은 제목 하나도 길면 목표의 절반 이내인 마지막 안전한 경계에서 자른다.
            if heading and count(heading) > target // 2:
                heading = heading[:_largest_fitting(
                    _atomic_ends(heading),
                    lambda end, heading=heading: count(heading[:end]) <= target // 2,
                ) or 0].rstrip()

        # 현재 문단의 조각을 문단 식별자와 원래 파싱 위치에 연결한다.
        raw_block = original_blocks[ref.order]
        original_changes = {}

        def source_at(
            start: int, end: int, changes: list[tuple[str, int, int, int, int]],
            cell: tuple[int, int] | None = None, ref: ParagraphRef = ref,
            raw_block=raw_block, block=block, original_changes=original_changes,
        ) -> ChunkSource:
            sheet_number = ref.location.sheet_number or sheet_numbers.get(ref.location.sheet)
            location = (replace(ref.location, sheet=None, sheet_number=sheet_number)
                        if sheet_number is not None else ref.location)
            if cell:
                # 원본 행 번호에 빈 구간이 있으면 블록 위치와 논리 좌표를 함께 사용한다.
                # 문서 행 범위가 연속이면 현재 셀의 행으로 위치를 좁힌다.
                if (location.row is not None and location.end_row is not None
                        and location.end_row - location.row + 1 == len(ref.table_rows)):
                    location = replace(location, row=location.row + cell[0], end_row=None)
                # 표 내부 행 범위도 연속이면 현재 셀의 행으로 좁힌다.
                if (location.table_row is not None and location.table_end_row is not None
                        and location.table_end_row - location.table_row + 1 == len(ref.table_rows)):
                    location = replace(location, table_row=location.table_row + cell[0], table_end_row=None)
            masked_span = _mapped_span(changes, start, end)
            original_span = None
            if source_is_original and masked_span:
                if cell not in original_changes:
                    before = raw_block.text if cell is None else raw_block.table_rows[cell[0]][cell[1]] or ""
                    after = block.text if cell is None else block.table_rows[cell[0]][cell[1]] or ""
                    original_changes[cell] = (
                        SequenceMatcher(None, before, after).get_opcodes() if before != after else None
                    )
                mapping = original_changes[cell]
                original_span = _mapped_span(mapping, *masked_span) if mapping is not None else masked_span
            return ChunkSource(ref.order, ref.hash, ref.occurrence, location, cell, masked_span, original_span)

        # 위치 복원용 원본 블록을 찾고 표라면 행 단위 처리를 준비한다.
        original = block if source_is_original else raw_block
        rows = list(_rows(ref, mask_text)) if block.kind.is_table else []
        if rows:
            for row in rows:
                # 원래 셀 값과 마스킹된 값의 차이를 셀별로 기록한다.
                cell_changes = {
                    cell: SequenceMatcher(None, original.table_rows[cell[0]][cell[1]] or "", value).get_opcodes()
                    for cell, _, value in row
                }
                # 행을 문자열로 옮길 때 열 제목과 값을 함께 보존한다.
                row_text = " | ".join(f"{label}: {value}" for _, label, value in row)
                # 참조 열을 제외하고 첫 열이나 ID 열에서 항목 ID 전체와 일치하는 값을 찾는다.
                item = next((
                    (cell, value) for cell, label, value in row
                    if not _REFERENCE_COLUMN.search(label)
                    and (cell[1] == 0 or "ID" in label.upper())
                    and any(value.upper() == item_id and kind not in {"TB", "COLUMN", "API"}
                            for item_id, kind, _, _ in find_ids(value))
                ), None)
                if item:
                    flush()
                # 행이 상한 이내라면 한 조각으로 보존하고 셀마다 출처를 남긴다.
                if fits(row_text):
                    append_piece(row_text, tuple(
                        source_at(0, len(value), cell_changes[cell], cell) for cell, _, value in row
                    ))
                    if item:
                        flush()
                    continue
                # 행을 나눌 때도 항목을 식별할 수 있도록 각 조각에 ID와 출처를 붙인다.
                item_prefix = ""
                item_sources = ()
                if item:
                    item_cell, item_id = item
                    item_prefix = f"{item_id}\n"
                    item_sources = (source_at(0, len(item_id), cell_changes[item_cell], item_cell),)
                # 긴 행은 셀 단위로 나누고 접두어에 포함된 ID 셀은 건너뛴다.
                for cell, label, value in row:
                    if item and cell == item_cell:
                        continue
                    prefix = f"{item_prefix}{label}: "
                    # 열 제목이 예산을 많이 쓰면 안전한 경계로 줄이거나 열 번호로 대체한다.
                    if count(join(prefix)) > target:
                        end = _largest_fitting(
                            _atomic_ends(label),
                            lambda end, label=label, item_prefix=item_prefix: count(join(f"{item_prefix}{label[:end]}: ")) <= target,
                        )
                        prefix = item_prefix + (f"{label[:end]}: " if end else f"열 {cell[1] + 1}: ")
                    # 항목 ID와 열 제목 공간을 포함해 계산하고 필요할 때만 셀 값을 나눈다.
                    ranges = [(0, len(value))] if fits(prefix + value) else _split_range(
                        value, 0, len(value), lambda part, prefix=prefix: fits(prefix + part)
                    )
                    for start, end in ranges:
                        fragment = value[start:end].strip()
                        if fragment:
                            # 앞 공백을 제거한 길이만큼 출처 시작 위치를 옮긴다.
                            start += len(value[start:end]) - len(value[start:end].lstrip())
                            source = source_at(start, start + len(fragment), cell_changes[cell], cell)
                            append_piece(prefix + fragment, (*item_sources, source))
                if item:
                    flush()
            continue

        # 일반 본문을 마스킹하고 남은 내용이 없으면 건너뛴다.
        text = mask_text(ref.text, ref.context)
        if not text:
            continue
        # 원래 본문과 비교해 위치를 기록하고 상한 이내라면 한 조각으로 보존한다.
        changes = SequenceMatcher(None, original.text, text).get_opcodes()
        if fits(text):
            append_piece(text, (source_at(0, len(text), changes),))
            continue

        # 긴 본문을 문장 단위로 처리할 수 있도록 문장 끝 위치를 구한다.
        sentence_ends = [match.end() for match in _SENTENCE_END.finditer(text) if match.end() < len(text)]
        # 오버랩 예산에는 제목과 모델 입력 포맷의 토큰을 제외한다.
        context_count = count(join(""))
        sentence_tail = None
        sentence_start = 0
        for sentence_end in [*sentence_ends, len(text)]:
            # 문장 하나가 상한을 넘을 때만 구·절 이하의 경계로 나눈다.
            whole = fits(text[sentence_start:sentence_end].strip())
            ranges = [(sentence_start, sentence_end)] if whole else _split_range(
                text, sentence_start, sentence_end, fits
            )
            for start, end in ranges:
                raw = text[start:end]
                if fragment := raw.strip():
                    # 앞뒤 공백을 제외한 실제 조각의 범위를 출처로 남긴다.
                    start += len(raw) - len(raw.lstrip())
                    sources = (source_at(start, start + len(fragment), changes),)
                    append_piece(fragment, sources, sentence_tail)
                    # 직전 후보를 비우고 짧은 완전한 문장만 다음 오버랩 후보로 기록한다.
                    sentence_tail = None
                    if (whole and sentence_overlap_tokens and not block.kind.is_table
                            and count(join(fragment)) - context_count <= sentence_overlap_tokens):
                        sentence_tail = (fragment, sources)
            sentence_start = sentence_end
    flush()
    # 문서 순서대로 확정한 청크를 반환한다.
    return chunks
