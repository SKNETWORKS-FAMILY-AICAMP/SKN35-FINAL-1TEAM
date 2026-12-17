"""
* HWP·HWPX 파서: kordoc 어댑터
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lxml import etree

from app.pipeline.parsing.hwp.hwp_headings import apply_headings, keep_prominent

Block = dict[str, Any]

PARSER_NAME = "kordoc"

_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
_SECTION_RE = re.compile(r"Contents/section(\d+)\.xml$")

_IMAGE_PARA_RE = re.compile(r"^\s*(\[이미지:[^\]]*\]\s*)+$")   # 이미지 자리만 있는 문단
_INLINE_TAG_RE = re.compile(r"</?(sup|sub|u|b|i|s|br)\s*/?>")  # kordoc이 글 안에 넣는 HTML 태그
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")       # kordoc이 글 안에 넣는 마크다운 그림 ![image](id)
# 표 칸 글에 남는 그림 자리 이름 (kordoc이 붙이는 image_001.png …). 그림은 추출하지 않고(CHG-01), 번호는 HWP·HWPX에서
# 매기는 차례가 달라("image_027.bmp" ↔ "image_028.bmp", rhwp 행정업무 편람 쌍) 같은 문서가 다르게 보였다 → 지운다
_IMAGE_NAME_RE = re.compile(r"(?m)^[ \t]*image_\d{3,}\.(?:png|jpe?g|bmp|gif|tiff?|wmf|emf|webp|svg)[ \t]*(?:\n|$)|\bimage_\d{3,}\.(?:png|jpe?g|bmp|gif|tiff?|wmf|emf|webp|svg)\b")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:[^()\s]|\([^()]*\))*\)")  # 하이퍼링크 [글자](주소) → 글자


def clean_text(text: str) -> str:
    """kordoc이 글에 붙인 표지를 원문 글자로 되돌린다 (정규화는 하지 않음)."""
    text = _MD_IMAGE_RE.sub("", text)
    text = _IMAGE_NAME_RE.sub("", text)
    text = _MD_LINK_RE.sub(lambda m: m[1].strip(), text)
    text = _INLINE_TAG_RE.sub("", text)
    return text.replace("\\$", "$")  # kordoc은 원문 '$'를 '\$'로 담는다


def _ws(s: str) -> str:
    """비교 키: 공백과 칸 구분자(/ |)를 뺀 글자.
    kordoc은 한 줄짜리 표(꼬리말 등)를 "법제처 / - / 국가법령정보센터"처럼 / 로 이어 문단으로 내기 때문."""
    return re.sub(r"[\s/|]+", "", s)


def hwpx_header_footer_texts(path: str | Path) -> set[str]:
    """HWPX 머리말·꼬리말 문단 글자 (공백 제거). HWP·읽기 실패면 빈 집합."""
    path = Path(path)
    if path.suffix.lower() != ".hwpx":
        return set()
    out: set[str] = set()
    try:
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if not _SECTION_RE.match(n):
                    continue
                root = etree.fromstring(z.read(n), parser=_SAFE_PARSER)
                for hf in root.iter("{*}header", "{*}footer"):
                    for p in hf.iter("{*}p"):
                        t = _ws("".join(t.text or "" for t in p.iter("{*}t")))
                        if t:
                            out.add(t)
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError):
        return set()
    return out


# 주석 번호: 숫자·기호·원문자로만 된 첫 토막 ("63)", "(2)", "*", "①"). 글자가 든 첫 단어("참고")는 번호가 아니다
_NOTE_MARK_RE = re.compile(r"^((?:\d|[^\w\s]|[\u2460-\u24ff]){1,8}?)\s+")


def strip_note_marks(note: str, host: str) -> str:
    """각주·미주 글 머리의 번호("63) …")를 뗀다. 그 번호가 본문(host)의 참조 부호로도 있을 때만.

    kordoc은 HWP에서는 번호를 주석 글 앞에 붙이고 HWPX에서는 붙이지 않아 같은 문서의 두 형식이 달랐다
    (rhwp task1725 쌍). 떼어 두면 두 형식이 같고, 앞에 각주가 늘어 번호가 밀려도 주석 글은 변경으로 잡히지 않는다.
    여러 주석은 "; "로 이어져 오므로 조각마다 본다.
    """
    parts = []
    for piece in note.split("; "):
        m = _NOTE_MARK_RE.match(piece)
        if m and m[1] in host:
            piece = piece[m.end():]
        parts.append(piece)
    return "; ".join(parts).strip()


def _cells(table: dict[str, Any]) -> list[dict[str, Any]]:
    """kordoc 표(cells[행][열]) → 칸 목록 (hwpx_parser.parse_table과 같은 형식)"""
    out = []
    covered: set[tuple[int, int]] = set()  # 병합 칸이 덮은 자리
    for r, row in enumerate(table.get("cells", [])):
        for c, cell in enumerate(row):
            # kordoc은 행·열을 꽉 채운 격자로 주고, 병합으로 덮인 자리에는 빈 칸을 채워 둔다 → 건너뛴다
            # (넣으면 병합 칸과 겹치는 가짜 칸이 생겨 표 해석(table_grid)이 열을 잘못 센다)
            if (r, c) in covered:
                continue
            rs, cs = max(cell.get("rowSpan", 1) or 1, 1), max(cell.get("colSpan", 1) or 1, 1)
            covered.update((r + i, c + j) for i in range(rs) for j in range(cs) if i or j)
            item: dict[str, Any] = {
                "row": r,
                "col": c,
                "row_span": cell.get("rowSpan", 1),
                "col_span": cell.get("colSpan", 1),
                "text": clean_text(cell.get("text", "")),
            }
            inner = [b["table"] for b in cell.get("blocks") or [] if b.get("type") == "table"]
            if inner:
                # 칸 text는 kordoc이 안쪽 표 글자까지 평탄화한 것 → 칸 자기 문단만 남긴다
                item["text"] = clean_text("\n".join(
                    b.get("text", "") for b in cell["blocks"] if b.get("type") != "table"
                )).strip()
                item["tables"] = [_cells(t) for t in inner]
            out.append(item)
    return out


def _shape(b: dict[str, Any]) -> tuple[int, bool] | None:
    """kordoc 문단의 (글자 크기(1/100pt), 모두 굵은가). 크기를 모르면 None.

    style은 문단에서 가장 많이 쓴 글자 모양이다 (HWP·HWPX 모두). 일부만 굵은 문단은 spans로 걸러낸다
    ("배송비는 **무료**" 같은 문단이 제목이 되지 않게).
    """
    style = b.get("style") or {}
    size = style.get("fontSize")
    if not size:
        return None
    spans = [s for s in b.get("spans") or [] if (s.get("text") or "").strip()]
    bold = bool(style.get("bold")) and all(s.get("bold") for s in spans)
    return round(float(size) * 100), bold


def kordoc_to_blocks(raw_blocks: list[dict[str, Any]], drop_texts: set[str] = frozenset()) -> list[Block]:
    """kordoc 블록 → 우리 블록. drop_texts(공백 뺀 글자)와 같은 문단은 뺀다(머리말·꼬리말)."""
    blocks: list[Block] = []

    def add(block: Block) -> None:
        block["order"] = len(blocks) + 1
        blocks.append(block)

    def walk(items: list[dict[str, Any]], para_no: int | None = None) -> None:
        for i, b in enumerate(items, start=1):
            no = para_no if para_no is not None else i
            locator = {"kind": "paragraph", "para_no": no}
            if b.get("pageNumber"):
                locator["page"] = b["pageNumber"]
            t = b.get("type")
            if b.get("role") in ("header", "footer"):
                continue  # 쪽마다 반복되는 머리말·꼬리말 (kordoc이 role로 표시, 수정판 kordoc)
            if t in ("paragraph", "heading"):
                # kordoc 제목도 일단 문단으로 → apply_headings가 다시 판단
                # 글자 모양(크기·굵게)을 넘겨, 번호 없는 굵은 소제목("IF-025 ERP 자재 마스터 수신")도 제목 후보가 되게 한다
                # (hwpx_parser.parse_hwpx와 같은 규칙: hwp_headings.keep_prominent)
                text = clean_text(b.get("text") or "").strip()
                if text and not _IMAGE_PARA_RE.match(text) and _ws(text) not in drop_texts:
                    block = {"type": "paragraph", "text": text, "locator": locator}
                    if (shape := _shape(b)) is not None:
                        block["_size"], block["_bold"] = shape
                    add(block)
            elif t == "table" and b.get("table"):
                cells = _cells(b["table"])
                filled = [_ws(c["text"]) for c in cells if _ws(c["text"])]
                if filled and drop_texts and all(x in drop_texts for x in filled):
                    continue  # 머리말·꼬리말 안의 표 (예: "법제처 | 국가법령정보센터")
                table = {"type": "table", "cells": cells, "locator": locator}
                caption = clean_text(b["table"].get("caption") or "").strip()
                if caption:
                    table["caption"] = caption  # '표 1 …' 캡션 → 표 제목으로 (document.to_blocks)
                add(table)
            elif t == "list":
                text = clean_text(b.get("text") or "").strip()
                if text:
                    add({"type": "paragraph", "text": text, "locator": locator})
                walk(b.get("children") or [], para_no=no)
            # image·separator: 글자가 없어 버림
            # 그림 블록의 footnoteText는 각주가 아니라 대체 글(hp:shapeComment, 기본값 "그림") — 그림은 추출하지 않는다
            if b.get("footnoteText") and t != "image":
                note = strip_note_marks(clean_text(b["footnoteText"]).strip(), clean_text(b.get("text") or ""))
                if note:
                    add({"type": "paragraph", "text": note, "locator": {**locator, "kind": "footnote"}})

    walk(raw_blocks)
    keep_prominent(blocks)
    return apply_headings(blocks)


# kordoc 실행 옵션 — HWP·HWPX가 같은 옵션을 써야 같은 문서가 같은 결과가 된다
# --no-images: 그림은 추출하지 않는다(CHG-01). 켜 두면 큰 문서는 JSON에 그림 base64가 실려 출력이 실패한다
# --keep-layout-tables·--keep-empty-cols: 표를 원본 격자 그대로. 기본값은 읽기용이라 틀 표·1행 표를 문단으로 풀고
#   빈 열을 잘라, 시험셋 HWPX 표 394개 기준 칸 일치 83.7% → 이 옵션으로 97.7% (Python SDK면 layout_tables="keep",
#   keep_trailing_empty_cols=True)
KORDOC_ARGS = ("--format", "json", "--no-images", "--keep-layout-tables", "--keep-empty-cols")


class KordocCliClient:
    """kordoc CLI를 문서마다 실행하는 최소 클라이언트 (KordocClient와 같은 parse() 모양).

    운영에서는 상주 워커를 쓰는 Python SDK(kordoc.KordocClient)로 바꾼다 — 의존성 추가는 백엔드와 협의.
    cli: kordoc dist/cli.js 경로 (없으면 환경 변수 KORDOC_CLI). node: Node 20 이상 실행 파일.
    """

    def __init__(self, cli: str | None = None, node: str = "node", timeout: float = 180.0):
        self.cli = cli or os.environ.get("KORDOC_CLI")
        if not self.cli:
            raise ValueError("kordoc cli.js 경로가 없음 (KORDOC_CLI 환경 변수 또는 cli 인자)")
        if not Path(self.cli).is_file():  # 잘못된 경로를 '파일 손상'으로 안내하지 않도록 설정 문제로 구분
            raise ValueError(f"kordoc cli.js가 없음: {self.cli}")
        self.node, self.timeout = node, timeout

    def parse(self, path: str) -> SimpleNamespace:
        proc = subprocess.run([self.node, self.cli, path, *KORDOC_ARGS],
                              check=False, capture_output=True, timeout=self.timeout)
        if proc.returncode != 0 or not proc.stdout.strip():
            err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            return SimpleNamespace(success=False, code=f"exit {proc.returncode}", error=err[-1] if err else "출력 없음", blocks=[])
        data = json.loads(proc.stdout)
        return SimpleNamespace(success=data.get("success", True), code=data.get("code"), error=data.get("error"),
                               blocks=data.get("blocks") or [], warnings=data.get("warnings") or [])


def parse_hwp(path: str | Path, client: Any, warnings: list[str] | None = None) -> list[Block]:
    """HWP·HWPX 파일을 kordoc으로 읽어 블록 목록으로. client: kordoc.KordocClient (호출하는 쪽이 관리).
    warnings: 주면 kordoc 경고(예: 'PARTIAL_PARSE' 일부만 읽음)를 '코드: 내용' 글로 덧붙인다."""
    path = Path(path).resolve()  # kordoc 워커는 작업 폴더가 달라서 절대 경로로 보낸다
    result = client.parse(str(path))
    if not result.success:
        raise ValueError(f"kordoc 파싱 실패 ({result.code}): {result.error}")
    if warnings is not None:
        for w in getattr(result, "warnings", None) or []:
            w = w if isinstance(w, dict) else getattr(w, "__dict__", {"message": str(w)})
            warnings.append(f"kordoc {w.get('code') or ''}: {w.get('message', '')}".strip())
    return kordoc_to_blocks(result.blocks, drop_texts=hwpx_header_footer_texts(path))
