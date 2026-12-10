"""API 서버와 Celery 워커가 함께 쓰는 Redis 키.

백엔드가 기록을 만들고 워커가 같은 기록을 읽고 바꾸므로, 한쪽만 고치면 서로 다른 키를 보게 된다.
"""

# 승인 요청 전 분석 기록 (백엔드가 만들고 워커는 result·impact만 바꾼다)
ANALYSIS_PREFIX = "documents:analysis"
# 업로드 기록 (업로드 ID → 저장 키·메타데이터)
UPLOAD_PREFIX = "documents:upload"
# 파싱 캐시 목록 (hash: 저장 키 → 서명 ID). 워커가 캐시를 저장할 때 올리고, Beat가 지난 서명의 캐시를 지운다
PARSED_CACHE_REGISTRY = "documents:parsed_cache"


def analysis_key(version_id: int) -> str:
    return f"{ANALYSIS_PREFIX}:{version_id}"


def upload_key(upload_id: str) -> str:
    return f"{UPLOAD_PREFIX}:{upload_id}"
