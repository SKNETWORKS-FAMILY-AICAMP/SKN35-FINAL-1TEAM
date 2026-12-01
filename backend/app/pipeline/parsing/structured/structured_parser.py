"""DOCX / PPTX / PDF / XLSX 구조 추출 실행 파일.

- 파일을 직접 실행하면 경로를 물어본다: python structured_parser.py
- 경로를 인자로 줘도 된다:              python structured_parser.py "파일.docx"
"""

import argparse
import glob
import re
import sys
from dataclasses import fields
from pathlib import Path

# 직접 실행 시 backend/ 를 import 경로에 추가 (structured → parsing → pipeline → app → backend)
_BACKEND = Path(__file__).resolve().parents[4]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.pipeline.models import Block, BlockKind, Location, ParsedDocument  # noqa: E402
from app.pipeline.parsing.structured import _PARSERS, ParseError, parser_for  # noqa: E402


# 안쪽 표를 담은 셀의 주소를 단일 주소 또는 범위로 표시한다.
def _parent_cell_range(location: Location) -> str:
    start, end = location.parent_table_cell, location.parent_table_cell_end
    return f"{start}:{end}" if end and end != start else start or ""


# 본문의 중첩 표 참조를 출력용 표 번호로 바꾼다.
def _numbered_reference_text(block: Block, table_numbers: dict) -> str | None:
    if block.table_reference_text is None:
        return None

    # 참조한 중첩 표의 키를 만들어 출력 번호를 조회한다.
    def renumber(match):
        child_key = (*block.location.table_key[:3], int(match[1]) - 1)
        number = table_numbers.get(child_key)
        return f"[중첩 표 {number} 참조]" if number is not None else match[0]

    return re.sub(r"\[중첩 표 (\d+) 참조\]", renumber, block.table_reference_text)


# 제목 계층을 한 줄로 정리해 읽는 순서대로 연결한다.
def _heading_path_line(pad: str, headings: tuple[str, ...]) -> str:
    path = " > ".join(" ".join(title.splitlines()) for title in headings)
    return f"{pad}    제목 경로: [{path}]"


def _table_location_ranges(result: ParsedDocument) -> dict[int, str]:
    """같은 표 번호를 가진 블록의 페이지나 슬라이드 범위를 표시한다."""
    positions: dict[int, dict[str, set[int]]] = {}
    for block in result.blocks:
        if block.table_number is None:
            continue
        for name in ("page", "slide"):
            if (position := getattr(block.location, name)) is not None:
                positions.setdefault(block.table_number, {}).setdefault(name, set()).add(position)
    return {
        number: ", ".join(
            f"{name}={min(found)}" + (f"~{max(found)}" if len(found) > 1 else "")
            for name, found in by_name.items()
        )
        for number, by_name in positions.items()
    }


# 파싱 결과를 블록 종류와 위치가 표시된 텍스트로 만든다.
def _format_result(target: str, result: ParsedDocument) -> str:
    lines = [
        f"파일: {target}",
        f"형식={result.source_format}  블록={len(result.blocks)}개  경고={list(result.warnings)}",
        "-" * 70,
    ]
    depth: dict[tuple, int] = {}
    numbers = {
        block.location.table_key: block.table_number for block in result.blocks if block.kind.is_table
    }
    opened = set()
    location_ranges = _table_location_ranges(result)
    for block in result.blocks:
        location = block.location
        key = location.table_key
        nested = location.parent_table_index is not None
        level = depth.get((*key[:3], location.parent_table_index), 0) + 1 if nested else 0
        pad = " " * (level * 6)
        is_table = block.kind.is_table
        if is_table and location.index is not None:
            depth[key] = level
        if is_table and block.table_number not in opened:
            opened.add(block.table_number)
            scope = location_ranges.get(block.table_number, "")
            if nested and (cell_range := _parent_cell_range(location)):
                scope = ", ".join(filter(None, (scope, f"parent_table_cell={cell_range}")))
            heading = "중첩 표" if nested else "table"
            lines.extend(("", f"{pad}[{heading} {block.table_number}]" + (f" ({scope})" if scope else "")))
            if block.heading_path:
                lines.append(_heading_path_line(pad, block.heading_path))
        if is_table:
            pad += "    "
        else:
            lines.append("")
        shown = {
            field.name: repr(value) for field in fields(location)
            if (value := getattr(location, field.name)) is not None
        }
        for start, end in (("row", "end_row"), ("table_row", "table_end_row")):
            if start in shown and end in shown:
                shown[start] += f"~{shown.pop(end)}"
        where = ", ".join(f"{name}={value}" for name, value in shown.items())
        lines.append(f"{pad}[{block.kind.value}] Location({where})")
        if block.heading_path and not is_table and block.kind != BlockKind.HEADING:
            lines.append(_heading_path_line(pad, block.heading_path))
        display_text = _numbered_reference_text(block, numbers) or block.text
        lines.extend(f"{pad}    {line}" for line in display_text.splitlines())
    return "\n".join(lines) + "\n"


# 파싱 결과를 parsing_test 폴더의 UTF-8 텍스트 파일로 저장한다.
def _write_parsed_result(target: str, result: ParsedDocument) -> Path:
    output_dir = Path(__file__).resolve().parent.parent / "parsing_test"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{Path(target).name}.parsed.txt"
    output_path.write_text(_format_result(target, result), encoding="utf-8")
    return output_path


# 경로를 받아 형식에 맞는 파서로 읽고 결과를 파일로 저장한다.
def main():
    cli = argparse.ArgumentParser(description="DOCX / PPTX / PDF / XLSX 구조 추출")
    cli.add_argument("path", nargs="?", help="원본 파일 (생략하면 입력받음)")
    args = cli.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    raw = args.path or input("파일 경로: ")
    path = Path(raw.strip().strip('"').strip("'"))
    if not path.is_file():
        # 확장자를 빼고 입력한 경우: 같은 이름의 지원 파일을 찾는다
        found = [p for p in path.parent.glob(glob.escape(path.name) + ".*") if p.suffix.lower().lstrip(".") in _PARSERS]
        if not found:
            sys.exit(f"파일을 찾을 수 없습니다: {path}")
        if len(found) > 1:
            names = ", ".join(p.name for p in found)
            sys.exit(f"같은 이름의 파일이 여러 개입니다. 확장자까지 입력하세요: {names}")
        path = found[0]
    try:
        result = parser_for(str(path)).parse(str(path))
    except ParseError as exc:
        sys.exit(str(exc))
    print(f"블록 {len(result.blocks)}개 추출")
    print(f"저장 완료: {_write_parsed_result(str(path), result)}")


if __name__ == "__main__":
    main()
