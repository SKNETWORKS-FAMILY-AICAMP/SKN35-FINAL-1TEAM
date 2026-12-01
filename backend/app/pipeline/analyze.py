"""
* 제출본 분석 진입점: 파서 고르기 → 파싱 → HEAD와 비교 → 덮어쓰기 검사 → 화면용 행

백엔드(업로드 뒤 작업)는 이 함수 하나만 부르고 결과를 버전별로 저장하면 된다.

    from app.pipeline.analyze import analyze, ParseError
    try:
        result = analyze(new_path, head_path=..., base_path=..., head_label="v3",
                         kordoc_cli=settings.KORDOC_CLI)
    except ParseError as exc:
        # 상태 FAILED, error = str(exc) (사용자에게 그대로 보여 줄 문구)
    payload = result.as_dict()   # GET /documents/versions/{id}/analysis 의 parser·changes·overwrite·warnings

- 새 문서: head_path 없이 부른다 → 파싱만 하고 비교하지 않는다 (changes = [])
- 수정본: head_path(현재 HEAD 원본)를 준다 → HEAD 대비 변경
- 덮어쓰기 검사: base_path(제출자가 받아서 고친 기준 버전 원본)가 HEAD와 다를 때만
- 순수 Python (fastapi·sqlalchemy·app.modules import 금지). 파일 경로만 받는다
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.pipeline.diff.diff import DocumentDiff, diff_documents, to_rows
from app.pipeline.diff.three_way import OverwriteCheck, check_overwrite
from app.pipeline.models import ParsedDocument
from app.pipeline.parsing.structured import parser_for
from app.pipeline.parsing.structured.base import DocumentParser, ParseError

__all__ = ["AnalysisResult", "ParseError", "analyze", "parser_for_file"]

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
    diff: DocumentDiff | None = None            # HEAD → 새 파일. 새 문서면 None
    overwrite: OverwriteCheck | None = None     # 기준 ≠ HEAD 일 때만
    head_label: str = ""                        # 경고 문구에 넣을 HEAD 버전 (예: "v3")
    warnings: tuple[str, ...] = field(default=())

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
        }


def analyze(
    new_path: str | Path,
    *,
    head_path: str | Path | None = None,
    base_path: str | Path | None = None,
    head_label: str = "",
    kordoc_cli: str | None = None,
) -> AnalysisResult:
    """제출 파일 하나를 분석한다. 어느 파일이든 읽지 못하면 ParseError (문구는 사용자용).

    new_path:  제출한 파일
    head_path: 현재 HEAD 원본 (새 문서면 None)
    base_path: 제출자가 받아서 고친 기준 버전 원본 (None이거나 HEAD와 같으면 덮어쓰기 검사 생략)
    """
    parsed: dict[Path, tuple[DocumentParser, ParsedDocument]] = {}

    def parse(path: str | Path) -> tuple[DocumentParser, ParsedDocument]:
        key = Path(path).resolve()
        if key not in parsed:
            parser = parser_for_file(key, kordoc_cli=kordoc_cli)
            parsed[key] = (parser, parser.parse(str(key)))
        return parsed[key]

    parser, mine = parse(new_path)
    warnings = list(mine.warnings)

    diff = overwrite = None
    if head_path is not None:
        _, head = _parse_stored(parse, head_path, "현재 HEAD")
        diff = diff_documents(head, mine)
        warnings.extend(diff.warnings)
        if base_path is not None and Path(base_path).resolve() != Path(head_path).resolve():
            _, base = _parse_stored(parse, base_path, "기준 버전")
            overwrite = check_overwrite(base, head, mine)

    return AnalysisResult(
        parser_name=parser.name,
        parser_version=parser.version,
        document=mine,
        diff=diff,
        overwrite=overwrite,
        head_label=head_label,
        warnings=tuple(warnings),
    )


def _parse_stored(parse, path, label: str):
    """이미 승인된 원본(HEAD·기준 버전)을 읽지 못하면 제출자 잘못이 아니므로 문구를 구분한다."""
    try:
        return parse(path)
    except ParseError as exc:
        raise ParseError(f"{label} 원본을 읽지 못했습니다: {exc}") from exc
