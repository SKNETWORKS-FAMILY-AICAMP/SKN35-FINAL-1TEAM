"""입력 가드레일 입구: 파일 검증 (파싱 전). 통과하면 조용히 끝나고, 걸리면 FileRejectedError."""

from pathlib import Path

from app.safety.guardrails.doc_guard.exceptions import (
    FileRejectedError,
    FileTooLargeError,
)
from app.safety.guardrails.doc_guard.ole_guard import check_hwp
from app.safety.guardrails.doc_guard.pdf_guard import check_pdf
from app.safety.guardrails.doc_guard.text_guard import TEXT_EXTENSIONS, check_text
from app.safety.guardrails.doc_guard.zip_guard import ZIP_REQUIRED, check_zip
from app.safety.guardrails.virus.base import VirusScanner

# 업로드 크기 상한 (50MB)
MAX_FILE_SIZE = 50 * 1024 * 1024

# 업로드 허용 확장자 전체 (PDF·HWP + ZIP 기반 형식 + 텍스트 형식)
ALLOWED_EXTENSIONS = {"pdf", "hwp", *ZIP_REQUIRED, *TEXT_EXTENSIONS}


def check_filename(filename: str) -> str:
    """웹·MCP에서 같은 원본 파일명 정책을 사용한다."""
    if (
        not filename
        or len(filename) > 255
        or filename in {".", ".."}
        or Path(filename).name != filename
        or any(char in filename for char in ("\\", "/", ":"))
        or any(ord(char) < 32 for char in filename)
    ):
        raise FileRejectedError("올바른 원본 파일명을 전달해주세요.")
    return filename


# 순서: 1.확장자 검사, 2.크기 검사, 3.악성 파일 검사, 4.형식별 검사
def check_file(
    path: Path,
    filename: str,
    scanner: VirusScanner,
    max_size: int = MAX_FILE_SIZE,
) -> None:
    """path: 임시 저장된 파일, filename: 사용자가 올린 원래 이름(확장자 판단용)."""

    check_filename(filename)
    # 1. 확장자: 대소문자 구분 없이 허용 목록에 있어야 한다
    extension = Path(filename).suffix.lower().lstrip(".")
    if extension not in ALLOWED_EXTENSIONS:
        raise FileRejectedError(
            f"허용되지 않는 확장자입니다. 가능한 형식: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    # 2. 크기: 빈 파일과 상한 초과를 거부한다
    size = path.stat().st_size
    if size == 0:
        raise FileRejectedError("빈 파일입니다.")
    if size > max_size:
        raise FileTooLargeError(
            f"파일 크기는 {max_size // (1024 * 1024)}MB를 초과할 수 없습니다."
        )

    # 3. 악성 파일 검사: 바이러스 스캐너를 통과해야 한다.
    if scanner.scan(path) is not None:
        raise FileRejectedError("악성코드가 발견된 파일입니다.")

    # 4. 내용: 형식별 검사로 넘긴다
    if extension == "pdf":
        check_pdf(path)
    elif extension == "hwp":
        check_hwp(path)
    elif extension in TEXT_EXTENSIONS:
        check_text(path)
    else:  # 1번을 통과하고 남는 것은 ZIP 기반 형식뿐이다
        check_zip(path, extension)
