"""
* 제출본 분석 진입점: 파서 고르기 → 파싱 → 개인정보 마스킹·인젝션 검사 → HEAD와 비교 → 덮어쓰기 검사 → 화면용 행

백엔드(업로드 뒤 작업)는 이 함수 하나만 부르고 결과를 버전별로 저장하면 된다.

    from app.pipeline.analyze import analyze, ParseError
    try:
        result = analyze(new_path, head_path=..., base_path=..., head_label="v3",
                         kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY)
    except ParseError as exc:
        # 상태 FAILED, error = str(exc) (사용자에게 그대로 보여 줄 문구)
    payload = result.as_dict()   # GET /documents/versions/{id}/analysis 의 parser·changes·overwrite·warnings·pii·injection

- 새 문서: head_path 없이 부른다 → 파싱만 하고 비교하지 않는다 (changes = [])
- 수정본: head_path(현재 HEAD 원본)를 준다 → HEAD 대비 변경
- 덮어쓰기 검사: base_path(제출자가 받아서 고친 기준 버전 원본)가 HEAD와 다를 때만
- HEAD 파싱 재사용: 승인된 HEAD는 바뀌지 않으므로 result.head_document를 dump_document()로 저장해 두고
  다음 분석에 head_document=load_document(...)로 넘기면 HEAD를 다시 파싱하지 않는다.
  저장 키에는 cache_signature(head_path)를 넣어 파서·pipeline 코드가 바뀌면 다시 파싱되게 한다.
- 개인정보: 파싱 직후 모든 문서(새 파일·HEAD·기준 버전)를 마스킹한 뒤 비교한다 → 결과·캐시에 원문이 남지 않는다.
  mask_key(서버 비밀 키)가 없으면 원문을 내보내지 않도록 ParseError (SEC-03)
- 인젝션: 새 파일만 검사해 규칙·위치를 결과에 담는다. 차단하지 않는다 (SUB-03)
- 순수 Python (fastapi·sqlalchemy·app.modules import 금지). 파일 경로만 받는다
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from app.pipeline.diff.diff import DocumentDiff, diff_documents, to_rows
from app.pipeline.diff.three_way import OverwriteCheck, check_overwrite
from app.pipeline.entities.extract import extract_entities
from app.pipeline.models import (
    Block,
    BlockKind,
    Entity,
    Location,
    ParsedDocument,
    TableCell,
)
from app.pipeline.normalizing.mask import (
    InjectionHit,
    MaskReport,
    find_injections,
    mask_document,
)
from app.pipeline.parsing.structured import parser_for
from app.pipeline.parsing.structured.base import DocumentParser, ParseError

__all__ = [
    "AnalysisResult",
    "ParseError",
    "analyze",
    "cache_signature",
    "dump_document",
    "load_document",
    "parser_for_file",
]

_PIPELINE_DIR = Path(__file__).resolve().parent
# 분석 결과를 바꾸는 pipeline 밖 코드 (바뀌면 캐시를 새로 만든다)
_SAFETY_DIRS = tuple(_PIPELINE_DIR.parent / "safety" / name for name in ("pii", "prompt_injection"))
_NO_KEY_MESSAGE = "개인정보 마스킹 키가 설정되지 않아 분석할 수 없습니다. 관리자에게 알려 주세요."

_HWP_EXTENSIONS = {"hwp", "hwpx"}
_TEXT_EXTENSIONS = {"md", "markdown", "txt"}


def parser_for_file(path: str | Path, *, kordoc_cli: str | None = None) -> DocumentParser:
    """확장자에 맞는 파서. HWP·HWPX는 kordoc 수정판, MD·TXT는 parsing/text, 나머지는 structured.parser_for.

    kordoc_cli: kordoc dist/cli.js 절대 경로. 백엔드 Settings는 .env를 os.environ에 넣지 않으므로
    settings.KORDOC_CLI를 넘겨야 한다 (없으면 환경 변수 KORDOC_CLI).
    """
    suffix = Path(path).suffix.lower().lstrip(".")
    if suffix in _HWP_EXTENSIONS:
        from app.pipeline.parsing.hwp.document import KordocParser
        from app.pipeline.parsing.hwp.hwp_parser import KordocCliClient

        try:
            client = KordocCliClient(cli=kordoc_cli)
        except ValueError as exc:  # cli 경로 없음 → 서버 설정 문제
            raise ParseError("한글 문서 파서(kordoc)가 설정되지 않았습니다. 관리자에게 알려 주세요.") from exc
        return KordocParser(client)
    if suffix in _TEXT_EXTENSIONS:
        from app.pipeline.parsing.text import MarkdownParser, TextParser

        return TextParser() if suffix == "txt" else MarkdownParser()
    return parser_for(str(path))


@dataclass(frozen=True)
class AnalysisResult:
    parser_name: str
    parser_version: str
    document: ParsedDocument                    # 새 파일 파싱 결과 (임베딩 등 다음 단계에서 재사용)
    head_document: ParsedDocument | None = None  # HEAD 파싱 결과 (다음 분석에서 재사용하도록 저장할 수 있음)
    diff: DocumentDiff | None = None            # HEAD → 새 파일. 새 문서면 None
    overwrite: OverwriteCheck | None = None     # 기준 ≠ HEAD 일 때만
    head_label: str = ""                        # 경고 문구에 넣을 HEAD 버전 (예: "v3")
    warnings: tuple[str, ...] = field(default=())
    entities: tuple[Entity, ...] = ()           # 새 파일의 산출물 ID (CHG-02). 판정 입력·참조 관계용, 화면 응답(as_dict)엔 없음
    pii: MaskReport = field(default_factory=lambda: MaskReport({}))          # 새 파일에서 가린 개인정보 건수 (승인 화면 APV-07)
    injections: tuple[InjectionHit, ...] = ()   # 새 파일의 인젝션 의심 문단 (SUB-03)

    @property
    def rows(self) -> list[dict[str, str]]:
        """화면·판정용 행: 유형, 위치, 항목, 이전 값, 이후 값 (표지·개정 이력 제외)"""
        return to_rows(self.diff, include_meta=False) if self.diff else []

    def as_dict(self) -> dict:
        """분석 API 응답의 parser·changes·overwrite·warnings 부분 (version_id·status·error는 백엔드가 채움)"""
        overwrite = None
        if self.overwrite and self.overwrite.has_losses:
            overwrite = {
                "count": len(self.overwrite.losses),
                "message": self.overwrite.message(self.head_label or "HEAD"),
            }
        return {
            "parser": {"name": self.parser_name, "version": self.parser_version},
            "changes": self.rows,
            "overwrite": overwrite,
            "warnings": list(self.warnings),
            "pii": {"total": self.pii.total, "by_type": dict(self.pii.by_type)},
            "injection": [{"rules": list(h.rules), "location": h.location} for h in self.injections],
        }


def analyze(
    new_path: str | Path,
    *,
    head_path: str | Path | None = None,
    base_path: str | Path | None = None,
    head_label: str = "",
    kordoc_cli: str | None = None,
    head_document: ParsedDocument | None = None,
    mask_key: str | None = None,
) -> AnalysisResult:
    """제출 파일 하나를 분석한다. 어느 파일이든 읽지 못하면 ParseError (문구는 사용자용).

    new_path:  제출한 파일
    head_path: 현재 HEAD 원본 (새 문서면 None)
    base_path: 제출자가 받아서 고친 기준 버전 원본 (None이거나 HEAD와 같으면 덮어쓰기 검사 생략)
    head_document: 저장해 둔 HEAD 파싱 결과(이 함수가 돌려준 마스킹본). 주면 head_path를 다시 파싱하지 않는다
    mask_key: 개인정보 토큰을 만드는 서버 비밀 키 (settings.PII_MASK_KEY). 바뀌면 같은 값도 다른 토큰이 된다
    """
    if not mask_key:
        raise ParseError(_NO_KEY_MESSAGE)
    parsed: dict[Path, tuple[DocumentParser, ParsedDocument]] = {}
    pii_reports: dict[Path, MaskReport] = {}
    raw_new: list[ParsedDocument] = []

    def parse(path: str | Path) -> tuple[DocumentParser, ParsedDocument]:
        key = Path(path).resolve()
        if key not in parsed:
            try:
                parser = parser_for_file(key, kordoc_cli=kordoc_cli)
                raw = parser.parse(str(key))
            except ParseError as exc:
                raise ParseError(_user_message(str(exc), key)) from exc
            if not raw_new:
                raw_new.append(raw)                     # 인젝션 검사는 원문으로 (새 파일만)
            masked, pii_reports[key] = mask_document(raw, mask_key)
            parsed[key] = (parser, masked)
        return parsed[key]

    parser, mine = parse(new_path)
    injections = find_injections(raw_new[0], mine)
    raw_new.clear()                                     # 원문은 더 들고 있지 않는다
    warnings = list(mine.warnings)

    diff = overwrite = head = None
    if head_path is not None:
        head = head_document or _parse_stored(parse, head_path, "현재 HEAD")[1]
        diff = diff_documents(head, mine)
        warnings.extend(diff.warnings)
        if base_path is not None and Path(base_path).resolve() != Path(head_path).resolve():
            _, base = _parse_stored(parse, base_path, "기준 버전")
            overwrite = check_overwrite(base, head, mine)

    return AnalysisResult(
        parser_name=parser.name,
        parser_version=parser.version,
        document=mine,
        head_document=head,
        diff=diff,
        overwrite=overwrite,
        head_label=head_label,
        warnings=tuple(warnings),
        entities=tuple(extract_entities(mine)),
        pii=pii_reports[Path(new_path).resolve()],
        injections=tuple(injections),
    )


def _user_message(message: str, path: Path) -> str:
    """ParseError 문구는 화면에 그대로 나간다. 파서가 실수로 서버 경로를 넣어도 파일 이름만 남긴다 (안전망)."""
    message = message.replace(str(path), path.name).replace(path.as_posix(), path.name)
    return message.replace(str(path.parent), "")


def _parse_stored(parse, path, label: str):
    """이미 승인된 원본(HEAD·기준 버전)을 읽지 못하면 제출자 잘못이 아니므로 문구를 구분한다."""
    try:
        return parse(path)
    except ParseError as exc:
        raise ParseError(f"{label} 원본을 읽지 못했습니다: {exc}") from exc


@lru_cache(maxsize=1)
def pipeline_fingerprint() -> str:
    """app/pipeline과 분석에 쓰는 safety(pii·prompt_injection) .py 파일 내용의 해시 (프로세스마다 한 번 계산).
    파서·정규화·diff·마스킹 규칙 중 하나라도 바뀌면 값이 달라진다 → 사람이 판 번호를 올리지 않아도 캐시가 새로 만들어진다."""
    h = hashlib.sha256()
    root = _PIPELINE_DIR.parent
    for f in sorted(p for d in (_PIPELINE_DIR, *_SAFETY_DIRS) for p in d.rglob("*.py")):
        h.update(f.relative_to(root).as_posix().encode("utf-8"))
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def cache_signature(path: str | Path, *, kordoc_cli: str | None = None, mask_key: str | None = None) -> str:
    """파싱·분석 결과를 저장할 때 키에 넣는 값: 파서 이름@버전 + 코드 해시 + 마스킹 키 식별자.
    - 파서 버전: 외부 엔진(kordoc 등)이 바뀐 경우
    - 코드 해시: 우리 파서·정규화·diff·마스킹 코드가 바뀐 경우 (버전 문자열을 안 올려도 잡힌다)
    - 키 식별자: 마스킹 키가 바뀌면 토큰이 달라지므로 (키 자체가 아니라 해시 앞자리)
    지원하지 않는 형식이거나 파서·키 설정이 없으면 ParseError."""
    if not mask_key:
        raise ParseError(_NO_KEY_MESSAGE)
    parser = parser_for_file(path, kordoc_cli=kordoc_cli)
    key_id = hashlib.sha256(f"skn35-mask-key:{mask_key}".encode()).hexdigest()[:8]
    return f"{parser.name}@{parser.version}#{pipeline_fingerprint()}~{key_id}"


def dump_document(doc: ParsedDocument) -> str:
    """ParsedDocument → JSON 문자열 (Redis 등에 저장용)."""
    return json.dumps(asdict(doc), ensure_ascii=False, separators=(",", ":"))


def load_document(text: str) -> ParsedDocument:
    """dump_document()의 역. 형식이 맞지 않으면 ValueError (호출하는 쪽은 다시 파싱하면 된다)."""
    try:
        data = json.loads(text)
        blocks = tuple(_load_block(b) for b in data["blocks"])
        return ParsedDocument(blocks=blocks, source_format=data["source_format"], warnings=tuple(data["warnings"]))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"저장된 파싱 결과 형식이 맞지 않음: {exc}") from exc


def _load_block(b: dict) -> Block:
    return Block(**{
        **b,
        "kind": BlockKind(b["kind"]),
        "location": Location(**b["location"]),
        "heading_path": tuple(b["heading_path"]),
        "table_columns": tuple(b["table_columns"]),
        "table_rows": tuple(tuple(row) for row in b["table_rows"]),
        "table_column_spans": tuple(tuple(span) for span in b["table_column_spans"]),
        "table_cells": tuple(
            TableCell(**{**c, "column_indexes": tuple(c["column_indexes"])}) for c in b["table_cells"]
        ),
    })
