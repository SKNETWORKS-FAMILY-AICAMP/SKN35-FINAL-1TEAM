"""Celery 워커 (백그라운드 작업). FastAPI와 다른 프로세스에서 돈다.

    celery_app.py  Celery 앱과 설정 (큐, 재시도, 예약)
    prepared.py    업로드 직후 미리 파싱한 결과를 Redis에 두는 형식 (워커가 쓰고 FastAPI가 읽는다)
    tasks/         작업 함수

실행 (backend/에서):
    uv run celery -A app.worker.celery_app worker -Q parse,default --pool=solo -l info   # macOS
    uv run celery -A app.worker.celery_app worker -Q parse,default -c 1 -l info          # Linux·Docker
"""
