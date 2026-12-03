"""PDF 검사."""

import re
import threading
from pathlib import Path

import pypdfium2 as pdfium

from app.safety.guardrails.document.exceptions import FileRejectedError

# PDF 안의 자바스크립트(/JavaScript)·외부 실행(/Launch) 항목을 찾는 정규식
# shortcut: 압축된 객체 안이나 #xx로 바꿔 쓴 이름은 못 찾는다. 필요하면 백신 검사를 붙인다.
PDF_ACTIVE_CONTENT = re.compile(rb"/(?:JavaScript|Launch)(?![A-Za-z])")

# PDFium은 스레드에 안전하지 않아 한 번에 하나씩 연다
_pdfium_lock = threading.Lock()


def check_pdf(path: Path) -> None:
    """시그니처, 스크립트·실행 동작, 암호·손상 여부, 스캔본(텍스트 없음) 여부를 검사한다."""
    data = path.read_bytes()
    # 시그니처: 진짜 PDF는 %PDF-로 시작한다
    if not data.startswith(b"%PDF-"):
        raise FileRejectedError("파일 내용이 확장자(pdf)와 다릅니다.")
    # 위험 동작
    if PDF_ACTIVE_CONTENT.search(data):
        raise FileRejectedError("스크립트나 실행 동작이 포함된 PDF는 제출할 수 없습니다.")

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
