"""
* 제출본 분석 진입점. 두 단계로 나뉜다 (사용자가 기다리는 시간을 줄이려고).

  1) prepare(새 파일)  — 업로드 직후 Celery에서. HEAD를 몰라도 되는 일:
     파서 고르기 → 파싱 → 개인정보 마스킹 → 인젝션 검사 (걸리면 InjectionBlocked)
  2) analyze(준비 결과, HEAD…) — "분석 시작" 뒤. HEAD와 비교 → 덮어쓰기 검사 → 화면용 행·변경 보기 묶음

    from app.pipeline.analyze import prepare, analyze, ParseError, InjectionBlocked
    # 업로드 직후 (Celery)
    try:
        prepared = prepare(new_path, kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY)
        저장: prepared.dumps()                  # 원문 없음 (마스킹본)
    except ParseError as exc:                  # InjectionBlocked 포함
        # 준비 상태 FAILED, error = str(exc) (사용자에게 그대로 보여 줄 문구)
    # "분석 시작" 뒤
    result = analyze(prepared=PreparedDocument.loads(저장값), head_path=..., base_path=..., head_label="v3",
                     kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY)
    payload = result.as_dict()   # GET /documents/versions/{id}/analysis 의 parser·changes·overwrite·warnings·pii·view
                                 # view(변경 보기 CHG-06)는 승인해 HEAD에 반영할 때 버전과 함께 저장한다

  analyze(new_path, …)처럼 파일 경로를 바로 주면 안에서 prepare()까지 한 번에 한다 (예전 방식 그대로).

- 새 문서: head_path 없이 부른다 → 파싱만 하고 비교하지 않는다 (changes = [])
- 수정본: head_path(현재 HEAD 원본)를 준다 → HEAD 대비 변경
- 덮어쓰기 검사: base_path(제출자가 받아서 고친 기준 버전 원본)가 HEAD와 다를 때만
- HEAD 파싱 재사용: 승인된 HEAD·기준 버전은 바뀌지 않으므로 파싱 결과를 저장해 두고
  head_document=·base_document=로 넘기면 다시 파싱하지 않는다 (Celery는 app/worker/parsed_cache.py).
  저장된 것이 없으면 prepare_stored(원본)로 만든다. 저장 키에는 cache_signature를 넣어 코드가 바뀌면 다시 파싱되게 한다.
- 개인정보: 파싱 직후 모든 문서(새 파일·HEAD·기준 버전)를 마스킹한 뒤 비교한다 → 결과·캐시에 원문이 남지 않는다.
  mask_key(서버 비밀 키)가 없으면 원문을 내보내지 않도록 ParseError (SEC-03)
- 인젝션: 새 파일만 검사한다. 한 곳이라도 걸리면 InjectionBlocked(ParseError의 하위)로 멈춘다 →
  영향 팀 판정 LLM에 들어가지 않는다. 문구에 위치·이유가 들어 있다 (SUB-03)
- 순수 Python (fastapi·sqlalchemy·app.modules import 금지). 파일 경로만 받는다
"""

from __future__ import annotations

import ast
import hashlib
import json
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from app.pipeline.diff.diff import DocumentDiff, diff_documents, to_rows
from app.pipeline.diff.minor import NEW_DOCUMENT, MinorCheck, classify_minor
from app.pipeline.diff.three_way import OverwriteCheck, check_overwrite
from app.pipeline.diff.view import ChangeView, change_view
from app.pipeline.models import (
    Block,
    BlockKind,
    Location,
    ParsedDocument,
    TableCell,
)
from app.pipeline.normalizing.mask import (
    InjectionHit,
    MaskReport,
    find_injections,
    injection_message,
    mask_document,
)
from app.pipeline.parsing.structured import parser_for
from app.pipeline.parsing.structured.base import DocumentParser, ParseError

__all__ = [
    "SUPPORTED_EXTENSIONS",
    "AnalysisResult",
    "InjectionBlocked",
    "ParseError",
    "PreparedDocument",
    "analyze",
    "cache_signature",
    "dump_document",
    "load_document",
    "parser_for_file",
    "prepare",
    "prepare_stored",
]

_PIPELINE_DIR = Path(__file__).resolve().parent
_APP_DIR = _PIPELINE_DIR.parent
# 파싱 캐시(prepare·prepare_stored 결과)를 바꾸는 코드만 지문에 넣는다. diff 보기·덮어쓰기 검사·엔티티·청킹은
# 캐시에 들어가지 않으므로 빼야, 그쪽을 고쳤을 때 모든 문서를 다시 파싱하지 않는다.
# 파싱·정규화 단계가 새로 다른 모듈을 import하면 여기에 더한다 (test_cache_fingerprint_covers_prepare_imports가 잡는다).
_FINGERPRINT_DIRS = (
    _PIPELINE_DIR / "parsing",
    _PIPELINE_DIR / "normalizing",
    _APP_DIR / "safety" / "pii",
    _APP_DIR / "safety" / "prompt_injection",
)
_FINGERPRINT_FILES = (
    _PIPELINE_DIR / "analyze.py",     # PreparedDocument 저장 형식, _parse
    _PIPELINE_DIR / "models.py",      # Block·ParsedDocument 형식
    _PIPELINE_DIR / "diff" / "diff.py",  # mask.find_injections가 쓰는 paragraph_refs·location_label
)
# 청크만 바꾸는 코드 (파싱 지문에 더해 임베딩 서명에 넣는다). 바뀌면 모든 HEAD 문서를 다시 임베딩하므로
# build_chunks가 실제로 쓰는 것만 넣는다. entities/ 폴더 전체를 넣으면 청크와 상관없는 references.py(판정 참조 경로)를
# 고쳐도 전부 다시 임베딩된다. build_chunks가 새 모듈을 import하면 여기에 더한다
# (test_chunking_fingerprint_covers_build_chunks_imports가 잡는다).
_CHUNKING_DIRS = (_PIPELINE_DIR / "chunking",)
_CHUNKING_FILES = (_PIPELINE_DIR / "entities" / "extract.py",)   # chunk.py가 ID를 찾을 때 쓴다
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


class InjectionBlocked(ParseError):
    """새 파일에 AI 지시로 보이는 문장이 있어 분석을 멈춤. 문구는 화면용(위치·이유), hits는 감사 로그용."""

    def __init__(self, hits: list[InjectionHit]) -> None:
        super().__init__(injection_message(hits))
        self.hits = tuple(hits)


@dataclass(frozen=True)
class PreparedDocument:
    """prepare() 결과: 마스킹을 마친 새 파일 (원문 없음). 업로드 직후 만들어 두고 "분석 시작" 때 쓴다."""
    parser_name: str
    parser_version: str
    document: ParsedDocument
    pii: MaskReport = field(default_factory=lambda: MaskReport({}))

    def dumps(self) -> str:
        """Redis 등에 저장용 JSON 문자열"""
        return json.dumps(
            {
                "parser": {"name": self.parser_name, "version": self.parser_version},
                "pii": self.pii.by_type,
                "document": json.loads(dump_document(self.document)),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def loads(cls, text: str) -> PreparedDocument:
        """dumps()의 역. 형식이 맞지 않으면 ValueError (호출하는 쪽은 prepare()를 다시 하면 된다)."""
        try:
            data = json.loads(text)
            return cls(
                parser_name=data["parser"]["name"],
                parser_version=data["parser"]["version"],
                document=load_document(json.dumps(data["document"])),
                pii=MaskReport(dict(data["pii"])),
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"저장된 준비 결과 형식이 맞지 않음: {exc}") from exc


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
    # 산출물 ID(엔티티)는 여기서 뽑지 않는다. 판정(worker/tasks/impact.py)·청킹이 필요할 때 extract_entities를 부른다
    pii: MaskReport = field(default_factory=lambda: MaskReport({}))          # 새 파일에서 가린 개인정보 건수 (승인 화면 APV-07)
    view: ChangeView | None = None              # 변경 보기 묶음 (CHG-06): 바뀐 문단 + 앞뒤 1문단. 새 문서면 None
    minor: MinorCheck = NEW_DOCUMENT            # 경미한 변경 판단 (승인·알림 없이 바로 반영할지)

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
            "view": self.view.as_dict() if self.view else None,
            "minor": self.minor.as_dict(),
        }


def prepare(
    new_path: str | Path,
    *,
    kordoc_cli: str | None = None,
    mask_key: str | None = None,
) -> PreparedDocument:
    """새 파일만 보고 할 수 있는 일: 파싱 → 마스킹 → 인젝션 검사. HEAD를 몰라도 된다 (업로드 직후 Celery용).

    읽지 못하면 ParseError, AI 지시로 보이는 문장이 있으면 InjectionBlocked (둘 다 문구는 사용자용).
    mask_key: 개인정보 토큰을 만드는 서버 비밀 키 (settings.PII_MASK_KEY). 바뀌면 같은 값도 다른 토큰이 된다
    """
    if not mask_key:
        raise ParseError(_NO_KEY_MESSAGE)
    key = Path(new_path).resolve()
    parser, raw = _parse(key, kordoc_cli)
    masked, pii = mask_document(raw, mask_key)
    hits = find_injections(raw, masked)         # 검사는 원문으로, 위치 글은 마스킹본으로
    del raw                                     # 원문은 더 들고 있지 않는다
    if hits:
        raise InjectionBlocked(hits)
    return PreparedDocument(parser.name, parser.version, masked, pii)


def prepare_stored(
    path: str | Path,
    *,
    label: str,
    kordoc_cli: str | None = None,
    mask_key: str | None = None,
) -> PreparedDocument:
    """이미 승인된 원본(HEAD·기준 버전)을 파싱 → 마스킹. 인젝션 검사는 하지 않는다 (제출 때 이미 했다).

    label: 읽지 못했을 때 문구에 넣을 이름 (예: "현재 HEAD"). 제출자 잘못이 아님을 구분한다.
    """
    if not mask_key:
        raise ParseError(_NO_KEY_MESSAGE)
    parser, raw = parse_stored_document(path, label=label, kordoc_cli=kordoc_cli)
    masked, pii = mask_document(raw, mask_key)
    return PreparedDocument(parser.name, parser.version, masked, pii)


def parse_stored_document(
    path: str | Path, *, label: str, kordoc_cli: str | None = None,
) -> tuple[DocumentParser, ParsedDocument]:
    """Parse an approved original for in-memory source offset mapping."""
    try:
        return _parse(Path(path).resolve(), kordoc_cli)
    except ParseError as exc:
        raise ParseError(f"{label} 원본을 읽지 못했습니다: {exc}") from exc


def analyze(
    new_path: str | Path | None = None,
    *,
    prepared: PreparedDocument | None = None,
    head_path: str | Path | None = None,
    base_path: str | Path | None = None,
    head_label: str = "",
    kordoc_cli: str | None = None,
    head_document: ParsedDocument | None = None,
    base_document: ParsedDocument | None = None,
    mask_key: str | None = None,
) -> AnalysisResult:
    """제출 파일 하나를 HEAD와 비교한다. 어느 파일이든 읽지 못하면 ParseError (문구는 사용자용).

    prepared:  prepare() 결과 (업로드 직후 만들어 둔 것). 주면 새 파일을 다시 파싱하지 않는다
    new_path:  prepared가 없을 때 제출한 파일 → 안에서 prepare()부터 한다 (InjectionBlocked 가능)
    head_path: 현재 HEAD 원본 (새 문서면 None)
    base_path: 제출자가 받아서 고친 기준 버전 원본 (None이거나 HEAD와 같으면 덮어쓰기 검사 생략)
    head_document: 저장해 둔 HEAD 파싱 결과(마스킹본). 주면 head_path 없이도 HEAD와 비교한다
    base_document: 저장해 둔 기준 버전 파싱 결과. 기준이 HEAD와 같으면 넘기지 않는다 (덮어쓰기 검사 생략)
    mask_key: HEAD·기준 버전도 같은 키로 마스킹해야 토큰이 맞는다 (prepared를 줘도 필요)
    """
    if not mask_key:
        raise ParseError(_NO_KEY_MESSAGE)
    if prepared is None:
        if new_path is None:
            raise TypeError("new_path나 prepared 중 하나는 있어야 합니다.")
        prepared = prepare(new_path, kordoc_cli=kordoc_cli, mask_key=mask_key)
    mine = prepared.document
    warnings = list(mine.warnings)

    def parse_masked(path: str | Path) -> ParsedDocument:
        _, raw = _parse(Path(path).resolve(), kordoc_cli)
        return mask_document(raw, mask_key)[0]

    diff = overwrite = head = None
    if head_document is not None or head_path is not None:
        head = head_document or _parse_stored(parse_masked, head_path, "현재 HEAD")
        diff = diff_documents(head, mine)
        warnings.extend(diff.warnings)
        base = base_document
        if base is None and base_path is not None and (
            head_path is None or Path(base_path).resolve() != Path(head_path).resolve()
        ):
            base = _parse_stored(parse_masked, base_path, "기준 버전")
        if base is not None:
            overwrite = check_overwrite(base, head, mine)

    return AnalysisResult(
        parser_name=prepared.parser_name,
        parser_version=prepared.parser_version,
        document=mine,
        head_document=head,
        diff=diff,
        view=change_view(head, mine, diff) if diff else None,
        overwrite=overwrite,
        minor=classify_minor(head, mine, diff, overwrite),
        head_label=head_label,
        warnings=tuple(warnings),
        pii=prepared.pii,
    )


def _parse(path: Path, kordoc_cli: str | None) -> tuple[DocumentParser, ParsedDocument]:
    """파서를 골라 읽는다. 실패 문구에서 서버 경로를 지운다."""
    try:
        parser = parser_for_file(path, kordoc_cli=kordoc_cli)
        return parser, parser.parse(str(path))
    except ParseError as exc:
        raise ParseError(_user_message(str(exc), path)) from exc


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
    """파싱 캐시를 바꾸는 코드(_FINGERPRINT_DIRS·_FINGERPRINT_FILES) 내용의 해시 (프로세스마다 한 번 계산).
    파서·정규화·마스킹·인젝션 규칙 중 하나라도 바뀌면 값이 달라진다 → 판 번호를 올리지 않아도 캐시가 새로 만들어진다."""
    return _code_hash({p for d in _FINGERPRINT_DIRS for p in d.rglob("*.py")} | set(_FINGERPRINT_FILES))


@lru_cache(maxsize=1)
def chunking_fingerprint() -> str:
    """청크를 바꾸는 코드의 해시. 파싱 캐시는 그대로 두고 임베딩만 다시 만들 때 쓴다."""
    return _code_hash({p for d in _CHUNKING_DIRS for p in d.rglob("*.py")} | set(_CHUNKING_FILES))


def _code_hash(files: set[Path]) -> str:
    h = hashlib.sha256()
    for f in sorted(files):
        h.update(f.relative_to(_APP_DIR).as_posix().encode("utf-8"))
        source = f.read_bytes()
        try:  # 주석·공백만 바꾼 수정은 값이 변하지 않게 구문 트리로 해시한다
            h.update(ast.dump(ast.parse(source)).encode("utf-8"))
        except SyntaxError:
            h.update(source)
    return h.hexdigest()[:12]


# 파서가 있는 확장자 전부 (지난 캐시 정리가 '지금 서명' 목록을 만들 때 쓴다)
SUPPORTED_EXTENSIONS = ("hwp", "hwpx", "md", "markdown", "txt", "docx", "pptx", "pdf", "xlsx")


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
        hidden = tuple(_load_block(b) for b in data.get("hidden_blocks", ()))
        return ParsedDocument(blocks=blocks, source_format=data["source_format"], warnings=tuple(data["warnings"]),
                              hidden_blocks=hidden)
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
