"""OLE 컨테이너 형식(HWP) 검사. 본문은 파싱하지 않고 내부 목차와 FileHeader만 본다."""

from pathlib import Path

import olefile

from app.safety.guardrails.document.exceptions import FileRejectedError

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


def check_hwp(path: Path) -> None:
    """OLE 목차, 필수 스트림, HWP 서명, 암호 여부를 검사한다."""
    try:
        with olefile.OleFileIO(path) as ole:  # OLE가 아니거나 목차가 깨졌으면 실패한다
            # 필수 항목이 폴더가 아닌 스트림(파일)으로 있는지 확인한다
            complete = all(ole.get_type(name) == olefile.STGTY_STREAM for name in HWP_REQUIRED)
            # 서명부터 속성 플래그까지만 읽는다
            header = ole.openstream("FileHeader").read(HWP_FLAGS_OFFSET + 4) if complete else b""
    except Exception as exc:  # 조작된 파일은 olefile에서 여러 종류의 예외가 날 수 있다
        raise FileRejectedError("손상되었거나 올바른 HWP 파일이 아닙니다.") from exc

    # 필수 스트림이 없거나 서명이 다르면 HWP가 아니다
    if not complete or not header.startswith(HWP_SIGNATURE):
        raise FileRejectedError("파일 내용이 확장자(hwp)와 다릅니다.")
    # 헤더가 플래그까지 닿지 않으면 잘린 파일이다
    if len(header) < HWP_FLAGS_OFFSET + 4:
        raise FileRejectedError("손상된 HWP 파일입니다.")
    # 리틀 엔디언 정수로 바꿔 암호·보안 비트를 확인한다
    if int.from_bytes(header[HWP_FLAGS_OFFSET:], "little") & HWP_LOCKED_FLAGS:
        raise FileRejectedError("암호나 보안(DRM)이 걸린 문서입니다. 해제하고 다시 올려 주세요.")
