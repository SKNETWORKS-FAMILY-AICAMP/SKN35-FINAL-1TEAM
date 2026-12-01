"""Structured parsers for modern Office files and text PDFs."""

from importlib import import_module
from pathlib import Path

from .base import DocumentParser, ParseError


_PARSERS = {"docx": "DocxParser", "pptx": "PptxParser", "pdf": "PdfParser", "xlsx": "XlsxParser"}


# 파일 확장자에 맞는 파서 클래스를 불러와 인스턴스를 반환한다.
def parser_for(path: str) -> DocumentParser:
    suffix = Path(path).suffix.lower().lstrip(".")
    class_name = _PARSERS.get(suffix)
    if class_name is None:
        raise ParseError(f"지원하지 않는 형식: {suffix!r}")
    module = import_module(f".{suffix}_parser", __name__)
    return getattr(module, class_name)()
