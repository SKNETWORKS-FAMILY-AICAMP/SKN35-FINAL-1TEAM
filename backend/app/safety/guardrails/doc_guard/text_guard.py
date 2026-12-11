"""텍스트 형식(md·txt) 검사."""

from pathlib import Path

from app.safety.guardrails.doc_guard.exceptions import FileRejectedError

# 일반 텍스트로 읽는 확장자
TEXT_EXTENSIONS = {"md", "txt"}
UTF16_MESSAGE = "유니코드(UTF-16)로 저장된 파일입니다. UTF-8로 저장해 다시 올려 주세요."


def check_text(path: Path) -> None:
    """UTF-8/CP949 디코딩 가능 여부, 널 문자(바이너리), 빈 내용을 검사한다."""
    data = path.read_bytes()
    # 메모장 '유니코드'(UTF-16) 저장: 아래 디코딩에서 널 문자로 걸려 "텍스트 파일이 아닙니다"가 되므로 먼저 안내한다
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise FileRejectedError(UTF16_MESSAGE)
    # UTF-8(BOM 허용)을 먼저, 안 되면 CP949(Windows 한글)로 읽는다
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # 두 인코딩 모두 실패
        raise FileRejectedError("읽을 수 없는 인코딩입니다. UTF-8 또는 CP949로 저장해 주세요.")

    # 널 문자가 있으면 이름만 바꾼 바이너리 파일로 본다
    # (BOM 없는 UTF-16도 여기서 걸린다)
    if "\x00" in text:
        raise FileRejectedError(f"텍스트 파일이 아니거나 {UTF16_MESSAGE}")
    # 공백·줄바꿈만 있는 파일
    if not text.strip():
        raise FileRejectedError("빈 파일입니다.")
