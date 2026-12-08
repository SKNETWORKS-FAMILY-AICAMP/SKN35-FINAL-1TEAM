"""Celery 워커 (백그라운드 작업). FastAPI와 다른 프로세스에서 돈다.

    celery_app.py    Celery 앱과 설정 (큐, 재시도, 예약)
    parsed_cache.py  파싱 결과 캐시 (저장소 {회사}/parsed/{file_hash}/…, 한 번 파싱한 파일은 다시 파싱하지 않는다)
    tasks/           작업 함수 (prepare_upload, analyze_version)

실행 (backend/에서):
    uv run celery -A app.worker.celery_app worker -Q parse,default --pool=solo -l info   # macOS
    uv run celery -A app.worker.celery_app worker -Q parse,default -c 1 -l info          # Linux·Docker
"""
