"""
* TXT 파서: 빈 줄 기준 문단 분할 + 밑줄 제목 + '|' 구분 표

- 인코딩: UTF-8(BOM 포함) → CP949 순서로 시도, 둘 다 안 되면 ParseError
- 제목: 다음 줄이 '====' / '----' 같은 밑줄이면 제목 ('=' 1단계, '-' 2단계, 그 외 3단계)
- 표: '|'로 나뉜 칸이 2개 이상인 줄이 2줄 이상 이어지면 표 (첫 줄을 열 이름으로 본다)
- 그 외: 빈 줄 사이 줄들을 한 문단으로 (줄바꿈은 그대로 둔다. 공백 정규화는 finalize_blocks 몫)
- 위치: 제목 경로 + 문단 순번(Location.index)

표를 Block으로 바꾸는 부분(pipe_table_blocks)은 MD 파서와 같이 쓴다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from itertools import count

from app.pipeline.models import Block, BlockKind, Location
from app.pipeline.parsing.structured.base import FormatParser, ParseError
from app.pipeline.parsing.structured.table_grid import (
    Grid,
    GridCell,
    is_caption,
    structured_blocks,
)

_UNDERLINE = re.compile(r"^\s*([=\-~#*_])\1{2,}\s*$")
_UNDERLINE_LEVEL = {"=": 1, "-": 2}
MAX_TABLE_COLUMNS = 1000   # 이보다 넓은 '|' 줄은 표로 보지 않는다


def decode_text(data: bytes) -> str:
    """UTF-8(BOM 포함) → CP949. 한국 공공·사내 문서의 TXT는 둘 중 하나가 대부분이다.
    BOM이 있는 UTF-16(메모장 '유니코드' 저장)도 받는다. BOM 없는 UTF-16은 구분할 수 없어 받지 않는다."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        # NUL은 텍스트 문서에 없다: BOM 없는 UTF-16이나 이름만 .txt인 바이너리 → 깨진 글자로 비교하지 않고 거절
        if "\x00" in text:
            break
        return text
    raise ParseError("글자 인코딩을 알 수 없는 텍스트 파일입니다. UTF-8로 저장해 다시 올려 주세요.")


def split_cells(line: str) -> list[str]:
    """'a | b | c' 또는 '| a | b |' → ['a', 'b', 'c']"""
    line = line.strip()
    line = line.removeprefix("|")
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)]


def is_table_line(line: str) -> bool:
    return "|" in line and len(split_cells(line)) >= 2


def pipe_table_blocks(
    rows: list[list[str]],
    title: str,
    heading_path: tuple[str, ...],
    next_index: Callable[[], int],
    *,
    explicit_header: bool = False,
) -> list[Block]:
    """칸 목록 행들 → 팀 공통 table_grid로 "열 이름: 값" 행 Block (HWP·DOCX와 같은 규칙)"""
    width = max(len(r) for r in rows)
    if width > MAX_TABLE_COLUMNS:
        # 엑셀 열 주소(최대 XFD)를 넘는 '|' 줄은 표가 아니다 → 줄마다 문단으로 (table_grid 주소 계산 오류 방지)
        return _rows_as_paragraphs(rows, title, heading_path, next_index)
    cells = [
        GridCell(row=i, column=j, end_row=i + 1, end_column=j + 1, text=row[j] if j < len(row) else "")
        for i, row in enumerate(rows)
        for j in range(width)
    ]
    grid = Grid(rows=len(rows), columns=width, cells=cells, title=title,
                header_hint=1, hint_is_explicit=explicit_header)
    return structured_blocks(grid, Location(), heading_path, next_index)


def _rows_as_paragraphs(rows: list[list[str]], title: str, heading_path: tuple[str, ...],
                        next_index: Callable[[], int]) -> list[Block]:
    lines = ([title] if title else []) + [" | ".join(c for c in r if c) for r in rows]
    return [Block(BlockKind.PARAGRAPH, Location(index=next_index()), line, heading_path=heading_path)
            for line in lines if line.strip()]


class HeadingStack:
    """제목 단계별 경로. 같은 단계 이하가 나오면 그 아래를 비운다."""

    def __init__(self) -> None:
        self._levels: list[tuple[int, str]] = []

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(text for _, text in self._levels)

    def push(self, level: int, text: str) -> tuple[str, ...]:
        self._levels = [(lv, t) for lv, t in self._levels if lv < level]
        self._levels.append((level, text))
        return self.path


def parse_txt(text: str) -> list[Block]:
    lines = [line.rstrip() for line in text.splitlines()]
    sequence = count()
    headings = HeadingStack()
    blocks: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            body = "\n".join(para).strip()
            if body:
                blocks.append(Block(BlockKind.PARAGRAPH, Location(index=next(sequence)), body,
                                    heading_path=headings.path))
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if not line.strip():
            flush()
            i += 1
            continue
        if _UNDERLINE.match(line):  # 앞 줄 없이 홀로 있는 구분선
            flush()
            i += 1
            continue
        underline = _UNDERLINE.match(nxt)
        if underline and not is_table_line(line):
            flush()
            text = line.strip()
            path = headings.push(_UNDERLINE_LEVEL.get(underline.group(1), 3), text)
            blocks.append(Block(BlockKind.HEADING, Location(index=next(sequence)), text, heading_path=path))
            i += 2
            continue
        if is_table_line(line) and is_table_line(nxt):
            # 표 바로 앞 문단이 '표 1. …' 한 줄이면 표 제목으로 넘긴다
            title = ""
            if len(para) == 1 and is_caption(para[0]):
                title = para.pop()
            flush()
            rows = []
            while i < len(lines) and is_table_line(lines[i]):
                rows.append(split_cells(lines[i]))
                i += 1
            blocks.extend(pipe_table_blocks(rows, title, headings.path, lambda: next(sequence)))
            continue
        para.append(line)
        i += 1
    flush()
    return blocks


class TextParser(FormatParser):
    """TXT: 외부 패키지 없이 직접 읽는다."""

    name = "txt-plain"
    version = "1.1"     # 분할 규칙이 바뀌면 올린다 (문서 버전 기록에 남음)
    extensions = ("txt",)

    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        with open(path, "rb") as f:
            return parse_txt(decode_text(f.read()))
