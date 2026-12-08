"""
* MD 파서: Markdown을 직접 읽는다 (Docling은 API 서버에 설치하지 않으므로)

- 제목: '# …' (1~6단계), 밑줄 제목('===' 1단계, '---' 2단계)
- 표: '| a | b |' 다음 줄이 '|---|---|' 구분선이면 표. 첫 행이 열 이름 (pipe_table_blocks)
- 목록: '- ', '* ', '+ ', '1. ', '1) ' → LIST_ITEM. 들여쓴 이어지는 줄은 같은 항목
- 코드 블록(``` / ~~~): 한 줄이 한 문단 (mermaid 다이어그램 등. 글자 그대로 비교, 기호만 있는 줄 제외)
- 인용(>)은 기호를 떼고 문단으로. 가로줄·HTML 주석은 건너뛴다
- 꾸밈 기호(**굵게**, *기울임*, `코드`, [링크](주소))는 떼고 글자만 남긴다. 이미지는 읽지 않는다
- 위치: 제목 경로 + 문단 순번(Location.index)
"""

from __future__ import annotations

import re
from itertools import count

from app.pipeline.models import Block, BlockKind, Location
from app.pipeline.parsing.structured.base import FormatParser
from app.pipeline.parsing.structured.table_grid import is_caption
from app.pipeline.parsing.text.txt_parser import (
    HeadingStack,
    decode_text,
    pipe_table_blocks,
    split_cells,
)

_ATX = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_RULE = re.compile(r"^ {0,3}([-*_])(\s*\1){2,}\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_QUOTE = re.compile(r"^ {0,3}>\s?")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_WORD = re.compile(r"\w")

# 길이 상한: 닫는 기호가 없는 '[a](' · '*a ' 반복 줄에서 시작점마다 끝까지 훑어 제곱 시간이 걸리지 않도록
_IMAGE = re.compile(r"!\[[^\]\n]{0,1000}\]\([^)\n]{0,2000}\)")
_LINK = re.compile(r"\[([^\]\n]{1,1000})\]\([^)\n]{0,2000}\)")
# '*' '~~'는 글자 사이에서도 꾸밈. '_'는 앞뒤가 글자면 꾸밈이 아니다 (TB_LOGIN_HISTORY, get_user_by_id)
_EMPHASIS = re.compile(r"(\*\*|\*|~~)(?=\S)(.{1,500}?)(?<=\S)\1")
_UNDERSCORE = re.compile(r"(?<!\w)(__|_)(?=\S)(.{1,500}?)(?<=\S)\1(?!\w)")
_CODE = re.compile(r"`([^`\n]{1,2000})`")


def _plain(text: str) -> str:
    text = _IMAGE.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _EMPHASIS.sub(r"\2", text)
    return _UNDERSCORE.sub(r"\2", text)


def inline_text(text: str) -> str:
    """꾸밈 기호를 떼고 글자만 (원문 내용은 바꾸지 않는다). `코드` 안은 꾸밈 기호를 떼지 않는다."""
    parts, pos = [], 0
    for m in _CODE.finditer(text):
        parts.append(_plain(text[pos:m.start()]))
        parts.append(m[1])
        pos = m.end()
    parts.append(_plain(text[pos:]))
    text = re.sub(r" {2,}", " ", "".join(parts))   # 이미지를 뗀 자리 등 겹친 공백 (MD에서 공백 수는 의미 없음)
    return text.replace("\\|", "|").strip()


def _is_table_start(line: str, nxt: str) -> bool:
    return "|" in line and bool(_TABLE_SEP.match(nxt)) and "-" in nxt


def parse_md(text: str) -> list[Block]:
    lines = [line.rstrip() for line in _COMMENT.sub("", text).splitlines()]
    sequence = count()
    headings = HeadingStack()
    blocks: list[Block] = []
    para: list[str] = []
    item: list[str] = []
    list_ids = count()
    list_id: str | None = None
    root_indent = 0
    root_marker = ""
    root_number: int | None = None

    def add(kind: BlockKind, body: str, *, list_id: str | None = None) -> None:
        if body.strip():
            blocks.append(Block(kind, Location(index=next(sequence)), body.strip(), heading_path=headings.path,
                                list_id=list_id))

    def flush(*, end_list: bool = True) -> None:
        nonlocal list_id
        if para:
            add(BlockKind.PARAGRAPH, inline_text(" ".join(s.strip() for s in para)))
            para.clear()
        if item:
            add(BlockKind.LIST_ITEM, inline_text(" ".join(s.strip() for s in item)), list_id=list_id)
            item.clear()
        if end_list:
            list_id = None

    def heading(level: int, raw: str) -> None:
        flush()
        text = inline_text(raw)
        if text:
            blocks.append(Block(BlockKind.HEADING, Location(index=next(sequence)), text,
                                heading_path=headings.push(level, text)))

    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""

        fence = _FENCE.match(line)
        if fence:
            flush()
            mark, body = fence.group(1), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                body.append(lines[i])
                i += 1
            # 코드는 한 줄이 한 단위 (mermaid 관계·컬럼 한 줄 추가를 정확히 잡도록). 꾸밈 기호는 떼지 않는다
            for code_line in body:
                if _WORD.search(code_line):     # '}' 같은 기호만 있는 줄은 뺀다
                    add(BlockKind.PARAGRAPH, code_line)
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        atx = _ATX.match(line)
        if atx:
            heading(len(atx.group(1)), atx.group(2))
            i += 1
            continue
        if para and len(para) == 1 and not item and _SETEXT.match(line):
            raw = para.pop()
            heading(1 if line.strip().startswith("=") else 2, raw)
            i += 1
            continue
        if _RULE.match(line):
            flush()
            i += 1
            continue
        if _is_table_start(line, nxt):
            title = ""
            if len(para) == 1 and is_caption(inline_text(para[0])):
                title = inline_text(para.pop())
            flush()
            rows = [[inline_text(c) for c in split_cells(line)]]
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append([inline_text(c) for c in split_cells(lines[i])])
                i += 1
            blocks.extend(pipe_table_blocks(rows, title, headings.path, lambda: next(sequence),
                                            explicit_header=True))
            continue
        listed = _LIST.match(line)
        if listed:
            flush(end_list=False)
            indent = len(listed.group(1).expandtabs(4))
            marker = listed.group(2)
            number = int(marker[:-1]) if marker[:-1].isdigit() else None
            if (list_id is None or indent < root_indent
                    or (indent == root_indent and (marker[-1] != root_marker
                        or (number == 1 and root_number is not None and root_number > 1)))):
                list_id = str(next(list_ids))
                root_indent = indent
                root_marker = marker[-1]
            if indent == root_indent:
                root_number = number
            item.append(listed.group(3))
            i += 1
            continue
        if item and line.startswith((" ", "\t")):
            item.append(line)      # 목록 항목의 이어지는 줄
            i += 1
            continue
        if item:
            flush()
        para.append(_QUOTE.sub("", line))
        i += 1
    flush()
    return blocks


class MarkdownParser(FormatParser):
    """MD: 외부 패키지 없이 직접 읽는다."""

    name = "md-plain"
    version = "1.2"     # 분할 규칙이 바뀌면 올린다 (문서 버전 기록에 남음)
    extensions = ("md", "markdown")

    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        with open(path, "rb") as f:
            return parse_md(decode_text(f.read()))
