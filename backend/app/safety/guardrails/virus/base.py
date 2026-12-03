"""바이러스 검사기의 규격(Port). 백신을 바꿔도 이 모양만 지키면 된다."""

from pathlib import Path
from typing import Protocol


class VirusScanner(Protocol):
    """바이러스 검사기가 갖춰야 하는 모양."""

    def scan(self, path: Path) -> str | None:
        """깨끗하면 None, 감염이면 바이러스 이름을 돌려준다. 검사하지 못하면 예외를 낸다."""
        ...
