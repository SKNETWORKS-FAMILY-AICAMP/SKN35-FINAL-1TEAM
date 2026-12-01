"""입력 가드레일: 파일 검증 (파싱 전). 통과하면 조용히 끝나고, 걸리면 FileRejectedError."""

import re
import threading
import zipfile
from pathlib import Path

import pypdfium2 as pdfium
from fastapi import status

from app.core.exceptions import AppError

MAX_FILE_SIZE = 50 * 1024 * 1024

# 압축 폭탄 기준. shortcut: 임의로 잡은 값, 실제 산출물이 걸리면 조정한다.
MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_TOTAL_SIZE = 500 * 1024 * 1024
MAX_ZIP_RATIO = 100
ZIP_RATIO_MIN_SIZE = 10 * 1024 * 1024  # 작은 XML은 정상이어도 압축률이 높다

# ZIP 형식별로 반드시 있어야 하는 내부 파일
ZIP_REQUIRED = {
    "docx": "word/document.xml",
    "pptx": "ppt/presentation.xml",
    "xlsx": "xl/workbook.xml",
    "hwpx": "Contents/header.xml",
}
TEXT_EXTENSIONS = {"md", "txt"}
ALLOWED_EXTENSIONS = {"pdf", "hwp", *ZIP_REQUIRED, *TEXT_EXTENSIONS}

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
HWP_SIGNATURE = b"HWP Document File"
HWP_FLAGS_OFFSET = 36  # 서명 32바이트 + 버전 4바이트
HWP_PASSWORD_FLAG = 0x02

# shortcut: 압축된 객체 안이나 #xx로 바꿔 쓴 이름은 못 찾는다. 필요하면 백신 검사를 붙인다.
PDF_ACTIVE_CONTENT = re.compile(rb"/(?:JavaScript|Launch)(?![A-Za-z])")

_pdfium_lock = threading.Lock()  # PDFium은 스레드에 안전하지 않다


class FileRejectedError(AppError):
    status_code = status.HTTP_400_BAD_REQUEST
    detail = "제출할 수 없는 파일입니다."


class FileTooLargeError(FileRejectedError):
    status_code = status.HTTP_413_CONTENT_TOO_LARGE


def check_file(path: Path, filename: str, max_size: int = MAX_FILE_SIZE) -> None:
    """path: 임시 저장된 파일, filename: 사용자가 올린 원래 이름(확장자 판단용)."""
    extension = Path(filename).suffix.lower().lstrip(".")
    if extension not in ALLOWED_EXTENSIONS:
        raise FileRejectedError(
            f"허용되지 않는 확장자입니다. 가능한 형식: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )

    size = path.stat().st_size
    if size == 0:
        raise FileRejectedError("빈 파일입니다.")
    if size > max_size:
        raise FileTooLargeError(f"파일 크기는 {max_size // (1024 * 1024)}MB를 초과할 수 없습니다.")

    if extension == "pdf":
        _check_pdf(path)
    elif extension == "hwp":
        _check_hwp(path)
    elif extension in TEXT_EXTENSIONS:
        _check_text(path)
    else:
        _check_zip(path, extension)


def _check_pdf(path: Path) -> None:
    data = path.read_bytes()
    if not data.startswith(b"%PDF-"):
        raise FileRejectedError("파일 내용이 확장자(pdf)와 다릅니다.")
    if PDF_ACTIVE_CONTENT.search(data):
        raise FileRejectedError("스크립트나 실행 동작이 포함된 PDF는 제출할 수 없습니다.")

    with _pdfium_lock:
        try:
            document = pdfium.PdfDocument(data)
            try:
                # shortcut: 글자가 하나라도 있으면 통과. 일부 쪽만 스캔인 문서는 파서 경고에 맡긴다.
                has_text = any(
                    page.get_textpage().get_text_range().strip() for page in document
                )
            finally:
                document.close()
        except pdfium.PdfiumError as exc:
            if "password" in str(exc).lower():
                raise FileRejectedError("암호가 걸린 PDF입니다. 암호를 풀고 다시 올려 주세요.") from exc
            raise FileRejectedError("손상되었거나 열 수 없는 PDF입니다.") from exc

    if not has_text:
        raise FileRejectedError("글자를 추출할 수 없는 스캔 PDF입니다. 텍스트 PDF로 제출해 주세요.")


def _check_hwp(path: Path) -> None:
    data = path.read_bytes()
    start = data.find(HWP_SIGNATURE)
    if not data.startswith(OLE_MAGIC) or start < 0:
        raise FileRejectedError("파일 내용이 확장자(hwp)와 다릅니다.")

    flags_at = start + HWP_FLAGS_OFFSET
    flags = data[flags_at : flags_at + 4]
    if len(flags) < 4:
        raise FileRejectedError("손상된 HWP 파일입니다.")
    if int.from_bytes(flags, "little") & HWP_PASSWORD_FLAG:
        raise FileRejectedError("암호가 걸린 문서입니다. 암호를 풀고 다시 올려 주세요.")


def _check_text(path: Path) -> None:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FileRejectedError("읽을 수 없는 인코딩입니다. UTF-8 또는 CP949로 저장해 주세요.")

    if "\x00" in text:
        raise FileRejectedError("텍스트 파일이 아닙니다.")
    if not text.strip():
        raise FileRejectedError("빈 파일입니다.")


def _check_zip(path: Path, extension: str) -> None:
    with path.open("rb") as file:
        if file.read(len(OLE_MAGIC)) == OLE_MAGIC:
            raise FileRejectedError(
                "암호가 걸렸거나 구형 형식의 문서입니다. 암호 없이 최신 형식으로 저장해 주세요."
            )
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                raise FileRejectedError("압축 내부 파일 수가 너무 많습니다.")

            total = sum(entry.file_size for entry in entries)
            compressed = sum(entry.compress_size for entry in entries)
            if total > MAX_ZIP_TOTAL_SIZE or (
                total > ZIP_RATIO_MIN_SIZE and total > compressed * MAX_ZIP_RATIO
            ):
                raise FileRejectedError("압축 폭탄으로 의심되는 파일입니다.")

            if any(entry.flag_bits & 0x1 for entry in entries):
                raise FileRejectedError("암호가 걸린 문서입니다. 암호를 풀고 다시 올려 주세요.")

            names = {entry.filename for entry in entries}
            if ZIP_REQUIRED[extension] not in names:
                raise FileRejectedError(f"파일 내용이 확장자({extension})와 다릅니다.")
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise FileRejectedError("매크로가 포함된 파일은 제출할 수 없습니다.")

            manifest = "META-INF/manifest.xml"
            if (
                extension == "hwpx"
                and manifest in names
                and b"encryption-data" in archive.read(manifest)
            ):
                raise FileRejectedError("암호가 걸린 문서입니다. 암호를 풀고 다시 올려 주세요.")
    except (zipfile.BadZipFile, NotImplementedError) as exc:
        raise FileRejectedError("손상되었거나 올바른 형식이 아닌 파일입니다.") from exc
