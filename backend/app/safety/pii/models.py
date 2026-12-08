"""개인정보 탐지 결과."""

from dataclasses import dataclass
from enum import Enum


class PiiType(str, Enum):
    RRN = "RRN"            # 주민등록번호 (외국인등록번호 포함)
    PHONE = "PHONE"
    ACCOUNT = "ACCOUNT"
    ADDRESS = "ADDRESS"    # 도로명·지번 주소
    NAME = "NAME"          # 명시적인 이름 필드에서 확인한 개인 이름


@dataclass(frozen=True)
class PiiFinding:
    """원본 값은 담지 않는다 (로그·DB로 새지 않게 위치만 기록)."""
    type: PiiType
    start: int
    end: int
