"""바이러스 검사: 어떤 파일에도 쓸 수 있는 공용 검사기.

백엔드는 설정으로 검사기를 골라 check_file()에 넘긴다:

    scanner = make_scanner(settings.CLAMAV_ENABLED, settings.CLAMAV_HOST, settings.CLAMAV_PORT)
    check_file(path, filename, scanner)
"""

from app.safety.guardrails.virus.base import VirusScanner
from app.safety.guardrails.virus.clamav import ClamAVScanner
from app.safety.guardrails.virus.noop import NoVirusScanner

__all__ = ["ClamAVScanner", "NoVirusScanner", "VirusScanner", "make_scanner"]


def make_scanner(enabled: bool, host: str = "127.0.0.1", port: int = 3310) -> VirusScanner:
    """enabled=True면 clamd에 보내 검사(배포), False면 검사 안 함(clamd 없는 로컬 개발)."""
    return ClamAVScanner(host, port) if enabled else NoVirusScanner()
