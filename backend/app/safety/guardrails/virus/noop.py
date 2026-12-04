"""검사 안 함 구현체: ClamAV(clamd)가 없는 로컬 개발용. 항상 '깨끗함'이라고 답한다.

배포에서 실수로 켜지면 악성 파일이 그대로 통과하므로, 처음 쓰일 때 경고 로그를 남긴다.
확장자·크기·매크로·형식 검사(doc_guard)는 이 검사기와 상관없이 그대로 한다.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class NoVirusScanner:
    """VirusScanner 규격을 따르지만 검사하지 않는다."""

    _warned = False

    def scan(self, path: Path) -> str | None:
        if not NoVirusScanner._warned:
            NoVirusScanner._warned = True
            logger.warning("바이러스 검사가 꺼져 있습니다 (CLAMAV_ENABLED=false). 배포 환경이면 켜야 합니다.")
        return None
