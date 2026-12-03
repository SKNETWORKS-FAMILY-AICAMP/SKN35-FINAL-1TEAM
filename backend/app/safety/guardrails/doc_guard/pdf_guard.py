"""PDF 검사."""

import re
import threading
import zlib
from pathlib import Path

import pypdfium2 as pdfium

from app.safety.guardrails.doc_guard.exceptions import FileRejectedError

# PDF 안의 자바스크립트(/JavaScript)·외부 실행(/Launch) 항목을 찾는 정규식
PDF_ACTIVE_CONTENT = re.compile(rb"/(?:JavaScript|Launch)(?![A-Za-z])")
# 이름 속 글자를 #xx(16진수)로 바꿔 쓴 표기. 예: /J#61vaScript
PDF_NAME_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")
# 스트림 시작 위치 ("endstream"은 제외)
PDF_STREAM = re.compile(rb"(?<!end)stream\s*")
# 압축 폭탄 기준: 압축을 푼 스트림 하나(100MB)와 전체 합계(1GB, 이미지가 많은 발표 자료는 300MB를 넘는다)
MAX_PDF_STREAM_SIZE = 100 * 1024 * 1024
MAX_PDF_TOTAL_SIZE = 1024 * 1024 * 1024
ACTIVE_MESSAGE = "스크립트나 실행 동작이 포함된 PDF는 제출할 수 없습니다."

# PDFium은 스레드에 안전하지 않아 한 번에 하나씩 연다
_pdfium_lock = threading.Lock()


def check_pdf(path: Path) -> None:
    """시그니처, 스크립트·실행 동작, 압축 폭탄, 암호·손상 여부, 스캔본(텍스트 없음) 여부를 검사한다."""
    data = path.read_bytes()
    # 시그니처: 진짜 PDF는 %PDF-로 시작한다
    if not data.startswith(b"%PDF-"):
        raise FileRejectedError("파일 내용이 확장자(pdf)와 다릅니다.")
    # 위험 동작
    if _has_active_content(data):
        raise FileRejectedError(ACTIVE_MESSAGE)
    # 압축 폭탄과 압축 객체 안에 숨긴 동작
    _check_streams(data)

    with _pdfium_lock:
        try:
            document = pdfium.PdfDocument(data)  # 암호·손상 파일은 여기서 실패한다
            try:
                # shortcut: 글자가 하나라도 있으면 통과. 일부 쪽만 스캔인 문서는 파서 경고에 맡긴다.
                has_text = any(page.get_textpage().get_text_range().strip() for page in document)
            finally:
                document.close()  # 성공·실패와 상관없이 닫는다
        except pdfium.PdfiumError as exc:
            # 오류 메시지로 암호와 손상을 구분한다
            if "password" in str(exc).lower():
                raise FileRejectedError("암호가 걸린 PDF입니다. 암호를 풀고 다시 올려 주세요.") from exc
            raise FileRejectedError("손상되었거나 열 수 없는 PDF입니다.") from exc

    # 스캔본: 모든 쪽에 추출할 글자가 없다
    if not has_text:
        raise FileRejectedError("글자를 추출할 수 없는 스캔 PDF입니다. 텍스트 PDF로 제출해 주세요.")


def _unescape_names(data: bytes) -> bytes:
    """#xx 표기를 원래 글자로 되돌린다."""
    return PDF_NAME_ESCAPE.sub(lambda match: bytes([int(match[1], 16)]), data)


def _has_active_content(data: bytes) -> bool:
    """#xx 표기를 원래 글자로 되돌린 뒤 위험한 이름을 찾는다."""
    return PDF_ACTIVE_CONTENT.search(_unescape_names(data)) is not None


def _check_streams(data: bytes) -> None:
    """압축(Flate) 스트림을 조금씩 풀며 크기를 재고, 압축 객체(ObjStm) 속의 위험 동작을 찾는다."""
    # shortcut: Flate 한 겹만 푼다. 다른 필터·겹압축·검사 시간까지 막으려면 별도 프로세스에 시간·메모리 제한을 둔다.
    view = memoryview(data)
    total = 0
    for match in PDF_STREAM.finditer(data):
        # 스트림 바로 앞의 객체 사전에 /ObjStm이 있으면 풀린 내용도 모아 둔다
        head = data[max(0, match.start() - 300) : match.start()]
        is_object_stream = b"/ObjStm" in _unescape_names(head)
        decompressor = zlib.decompressobj()
        size = 0
        parts = []
        position = match.end()
        try:
            while position < len(data) and not decompressor.eof:
                part = decompressor.decompress(
                    view[position : position + 65536], MAX_PDF_STREAM_SIZE + 1 - size
                )
                position += 65536
                size += len(part)
                if size > MAX_PDF_STREAM_SIZE or total + size > MAX_PDF_TOTAL_SIZE:
                    raise FileRejectedError("압축 폭탄으로 의심되는 PDF입니다.")
                if is_object_stream:
                    parts.append(part)
        except zlib.error:  # Flate가 아니거나 깨진 스트림. 열 수 있는지는 PDFium이 판단한다
            pass
        total += size
        if parts and _has_active_content(b"".join(parts)):
            raise FileRejectedError(ACTIVE_MESSAGE)
