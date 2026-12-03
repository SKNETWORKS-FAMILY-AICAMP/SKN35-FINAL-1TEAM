"""
* HWP·HWPX dict 블록 → 공통 결과 모델(ParsedDocument의 Block)
* 표 해석(헤더 판정, 행 → "열 이름: 값" 문장)은 팀 공통 table_grid에 맡긴다
"""

from __future__ import annotations

import json
import os
import subprocess
from itertools import count
from pathlib import Path
from typing import Any

from app.pipeline.models import Block, BlockKind, Location
from app.pipeline.parsing.structured.base import FormatParser, ParseError
from app.pipeline.parsing.structured.table_grid import (
    Grid,
    GridCell,
    is_caption,
    structured_blocks,
)

DictBlock = dict[str, Any]
ADAPTER_REVISION = 2   # 2: 각주 번호 떼기를 숫자·기호 토막으로 제한 (2026-12-03)


def to_grid(cells: list[dict[str, Any]], title: str = "") -> Grid:
    """칸 목록(row, col, row_span, col_span, text, tables, embedded) → Grid"""
    grid_cells = []
    for c in cells:
        text = "\n".join(
            x for x in [c.get("text", ""), *(e["text"] for e in c.get("embedded", []))] if x
        )
        grid_cells.append(GridCell(
            row=c["row"],
            column=c["col"],
            end_row=c["row"] + max(c.get("row_span") or 1, 1),
            end_column=c["col"] + max(c.get("col_span") or 1, 1),
            text=text,
            bold=None,
            children=[to_grid(t) for t in c.get("tables", []) if t],
        ))
    rows = max((g.end_row for g in grid_cells), default=0)
    columns = max((g.end_column for g in grid_cells), default=0)
    return Grid(rows=rows, columns=columns, cells=grid_cells, title=title)


def to_blocks(dict_blocks: list[DictBlock]) -> list[Block]:
    """parse_hwpx()·kordoc_to_blocks() 결과를 Block 목록으로.

    - heading의 heading_path는 자기 자신까지 포함한다 (DOCX 파서와 같은 규칙)
    - 표 바로 앞 문단이 '표 1. …' 모양이면 표 제목으로 넘기고 문단으로는 내지 않는다
    - 글상자·각주·미주도 PARAGRAPH (Location에 종류 필드가 없음)
    """
    sequence = count()
    out: list[Block] = []
    for i, b in enumerate(dict_blocks):
        path = tuple(b.get("heading_path", ()))
        if b["type"] == "table":
            prev = dict_blocks[i - 1] if i else None
            title = b.get("caption") or (prev["text"] if prev and prev["type"] == "paragraph" and is_caption(prev["text"]) else "")
            grid = to_grid(b["cells"], title=title)
            if grid.cells:
                out.extend(structured_blocks(grid, Location(), path, lambda: next(sequence)))
            continue
        nxt = dict_blocks[i + 1] if i + 1 < len(dict_blocks) else None
        if b["type"] == "paragraph" and nxt and nxt["type"] == "table" and is_caption(b["text"]):
            continue  # 표 제목은 표와 함께 한 번만 낸다
        if b["type"] == "heading":
            out.append(Block(BlockKind.HEADING, Location(index=next(sequence)), b["text"],
                             heading_path=path + (b["text"],)))
        else:
            out.append(Block(BlockKind.PARAGRAPH, Location(index=next(sequence)), b["text"],
                             heading_path=path))
    return out


class KordocParser(FormatParser):
    """HWP·HWPX: kordoc(수정판)으로 읽는다 — 서비스 기본 (2026-11-23 결정: 같은 문서는 형식과 무관하게 같은 블록).

    client: KordocClient 또는 KordocCliClient. 없으면 KordocCliClient()(환경 변수 KORDOC_CLI).
    """

    name = "kordoc"
    extensions = ("hwp", "hwpx")

    def __init__(self, client=None):
        self._client = client

    @property
    def version(self) -> str:
        """kordoc 엔진 버전 (cli.js 위 package.json) + 어댑터 판. 수정판이면 '+skn35' (예: 4.25.31+skn35.a2)."""
        cli = getattr(self._client, "cli", None) or os.environ.get("KORDOC_CLI")
        try:
            root = Path(cli).resolve().parent.parent
            version = json.loads((root / "package.json").read_text(encoding="utf-8"))["version"]
        except (TypeError, OSError, KeyError, ValueError):
            return "unknown"
        # 수정판(build_kordoc.sh로 패치 적용)이면 표시 — 문서 버전 기록에서 원본 kordoc 결과와 구분한다
        version += "+skn35" if (root / "tests" / "fork-role-equation-caption.test.ts").exists() else ""
        # 어댑터(kordoc 결과 → 블록) 판: 문서 버전 기록에서 같은 kordoc이라도 어댑터 규칙이 달랐음을 구분한다
        # (캐시 무효화는 analyze.cache_signature의 코드 해시가 자동으로 한다)
        return f"{version}.a{ADAPTER_REVISION}"

    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        from app.pipeline.parsing.hwp.hwp_parser import KordocCliClient, parse_hwp

        try:
            if self._client is None:
                self._client = KordocCliClient()
        except ValueError as exc:
            raise ParseError("한글 문서 파서(kordoc)가 설정되지 않았습니다. 관리자에게 알려 주세요.") from exc
        # 화면에 서버 경로·명령이 나가지 않도록 kordoc 실행 문제는 여기서 사용자용 문구로 바꾼다
        try:
            return to_blocks(parse_hwp(path, self._client, warnings))
        except subprocess.TimeoutExpired as exc:
            raise ParseError("한글 문서를 읽는 시간이 너무 오래 걸려 중단했습니다. 문서를 나눠서 다시 올려 주세요.") from exc
        except OSError as exc:  # node 실행 파일 없음 등 서버 설정 문제
            raise ParseError("한글 문서 파서(kordoc)를 실행하지 못했습니다. 관리자에게 알려 주세요.") from exc
        except ValueError as exc:
            if "암호" in str(exc) or "password" in str(exc).lower():
                raise ParseError("암호가 걸린 문서입니다. 암호를 풀고 다시 올려 주세요.") from exc
            # 화면에는 사용자용 문구만, kordoc 원문(exit 코드 등)은 __cause__로 남겨 로그에서 본다
            raise ParseError("한글 문서를 읽지 못했습니다. 파일이 손상되지 않았는지 확인해 주세요.") from exc


class HwpxParser(FormatParser):
    """HWPX: zip 안의 XML을 직접 읽는다 (hwpx_parser.parse_hwpx). kordoc 비교 기준선·대체용."""

    name = "hwpx-xml"
    extensions = ("hwpx",)
    _package = "lxml"

    def _read(self, path: str, warnings: list[str]) -> list[Block]:
        from app.pipeline.parsing.hwp.hwpx_parser import parse_hwpx

        return to_blocks(parse_hwpx(path))
