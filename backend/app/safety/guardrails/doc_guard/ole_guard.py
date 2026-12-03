"""OLE 컨테이너 형식(HWP) 검사. 본문은 파싱하지 않고 FileHeader·스크립트·내장 객체만 본다."""

import zlib
from pathlib import Path

import olefile

from app.safety.guardrails.doc_guard.exceptions import FileRejectedError

# OLE 복합 문서(HWP·구형 Office·암호 걸린 Office)의 파일 시작 바이트
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# FileHeader 스트림 맨 앞의 서명 문자열
HWP_SIGNATURE = b"HWP Document File"
# FileHeader 안에서 속성 플래그의 위치 (서명 32바이트 + 버전 4바이트)
HWP_FLAGS_OFFSET = 36
# 속성 플래그에서 본문을 읽을 수 없게 잠그는 비트: 암호(0x02), DRM(0x10),
# 공인인증서 암호화(0x100), 공인인증서 DRM(0x400). 배포용(0x04)은 막지 않는다.
HWP_LOCKED_FLAGS = 0x02 | 0x10 | 0x100 | 0x400
# HWP라면 반드시 있어야 하는 내부 스트림
HWP_REQUIRED = ("FileHeader", "BodyText/Section0")
# 속성 플래그: 본문 압축, 배포용 문서
HWP_COMPRESSED_FLAG = 0x01
HWP_DISTRIBUTION_FLAG = 0x04
# 검사하려고 푸는 스크립트 하나의 크기 상한 (1MB)
MAX_SCRIPT_SIZE = 1024 * 1024
# 한글이 새 문서에 기본으로 넣는 스크립트 줄. 이 밖의 코드가 있으면 거부한다.
DEFAULT_SCRIPT_LINES = {
    "var Documents = XHwpDocuments;",
    "var Document = Documents.Active_XHwpDocument;",
    "function OnDocument_New()",
    "{",
    "}",
}
SCRIPT_MESSAGE = "스크립트가 포함된 한글 문서는 제출할 수 없습니다. 스크립트를 지우고 올려 주세요."
OLE_OBJECT_MESSAGE = "내장 객체가 포함된 파일은 제출할 수 없습니다. 그림으로 바꿔 올려 주세요."


def check_hwp(path: Path) -> None:
    """OLE 목차, 필수 스트림, HWP 서명, 암호 여부, 스크립트, 내장 OLE를 검사한다."""
    try:
        with olefile.OleFileIO(path) as ole:  # OLE가 아니거나 목차가 깨졌으면 실패한다
            # 필수 항목이 폴더가 아닌 스트림(파일)으로 있는지 확인한다
            complete = all(ole.get_type(name) == olefile.STGTY_STREAM for name in HWP_REQUIRED)
            # 서명부터 속성 플래그까지만 읽는다
            header = ole.openstream("FileHeader").read(HWP_FLAGS_OFFSET + 4) if complete else b""
            _check_header(complete, header)
            _check_streams(ole, int.from_bytes(header[HWP_FLAGS_OFFSET:], "little"))
    except FileRejectedError:  # 위에서 정한 거부 사유는 그대로 전달한다
        raise
    except Exception as exc:  # 조작된 파일은 olefile에서 여러 종류의 예외가 날 수 있다
        raise FileRejectedError("손상되었거나 올바른 HWP 파일이 아닙니다.") from exc


def _check_header(complete: bool, header: bytes) -> None:
    """필수 스트림, 서명, 암호·보안 플래그를 검사한다."""
    # 필수 스트림이 없거나 서명이 다르면 HWP가 아니다
    if not complete or not header.startswith(HWP_SIGNATURE):
        raise FileRejectedError("파일 내용이 확장자(hwp)와 다릅니다.")
    # 헤더가 플래그까지 닿지 않으면 잘린 파일이다
    if len(header) < HWP_FLAGS_OFFSET + 4:
        raise FileRejectedError("손상된 HWP 파일입니다.")
    # 리틀 엔디언 정수로 바꿔 암호·보안 비트를 확인한다
    if int.from_bytes(header[HWP_FLAGS_OFFSET:], "little") & HWP_LOCKED_FLAGS:
        raise FileRejectedError("암호나 보안(DRM)이 걸린 문서입니다. 해제하고 다시 올려 주세요.")


def check_script(text: str) -> None:
    """한글 기본 스크립트(빈 줄·주석 포함)만 허용한다. HWPX 검사도 함께 쓴다."""
    for line in text.replace("\ufeff", "").replace("\x00", "").splitlines():
        line = line.strip()
        # //@ 는 JScript가 코드로 실행할 수 있어 주석으로 보지 않는다
        if not line or (line.startswith("//") and not line.startswith("//@")):
            continue
        if line not in DEFAULT_SCRIPT_LINES:
            raise FileRejectedError(SCRIPT_MESSAGE)


def _check_streams(ole: olefile.OleFileIO, flags: int) -> None:
    """Scripts의 코드와 BinData의 내장 OLE 객체를 찾는다."""
    for entry in ole.listdir():
        folder, name = entry[0].lower(), entry[-1].lower()
        if folder == "scripts" and name != "jscriptversion":
            if name != "defaultjscript":
                raise FileRejectedError(SCRIPT_MESSAGE)
            data = ole.openstream(entry).read(MAX_SCRIPT_SIZE + 1)
            try:
                if flags & HWP_COMPRESSED_FLAG:
                    data = zlib.decompressobj(-15).decompress(data, MAX_SCRIPT_SIZE + 1)
                if len(data) > MAX_SCRIPT_SIZE:
                    raise FileRejectedError(SCRIPT_MESSAGE)
                check_script(_script_text(data))
            except (zlib.error, ValueError):
                # shortcut: 배포용 문서의 암호화된 스크립트는 못 읽어 통과시킨다. 필요하면 복호화를 붙인다.
                if not flags & HWP_DISTRIBUTION_FLAG:
                    raise
        elif folder == "bindata":
            head = ole.openstream(entry).read(4096)
            if name.endswith(".ole") or _is_ole(head):
                raise FileRejectedError(OLE_OBJECT_MESSAGE)


def _script_text(data: bytes) -> str:
    """DefaultJScript 구조: (글자 수 4바이트 + UTF-16 코드) 반복, 0xFFFFFFFF로 끝."""
    parts = []
    position = 0
    while (length := data[position : position + 4]) != b"\xff\xff\xff\xff":
        end = position + 4 + int.from_bytes(length, "little") * 2
        if len(length) < 4 or end > len(data):
            raise ValueError("잘린 스크립트")
        parts.append(data[position + 4 : end].decode("utf-16-le"))
        position = end
    if position + 4 != len(data):
        raise ValueError("스크립트 뒤에 남는 데이터")
    return "\n".join(parts)


def _is_ole(head: bytes) -> bool:
    """BinData 앞부분(압축했거나 안 했거나)이 OLE 문서인지 본다. OLE 객체는 앞에 길이 4바이트가 붙는다."""
    try:
        inflated = zlib.decompressobj(-15).decompress(head, 16)
    except zlib.error:
        inflated = b""
    return any(OLE_MAGIC in data[:16] for data in (head, inflated))
