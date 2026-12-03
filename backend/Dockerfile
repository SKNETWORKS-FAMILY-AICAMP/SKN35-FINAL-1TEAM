# 백엔드(FastAPI) 배포 이미지 — docker-compose.prod.yml 에서 빌드

# 1) 수정판 kordoc 빌드 (HWP·HWPX 파서, Node 20 이상 필요 — tools/kordoc/README.md)
FROM node:24-bookworm-slim AS kordoc
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY tools/kordoc /tmp/kordoc
RUN bash /tmp/kordoc/build_kordoc.sh /opt/kordoc

# 2) 실행 이미지
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv
# kordoc 은 PATH 의 node 로 실행된다 (hwp_parser.KordocCliClient)
COPY --from=kordoc /usr/local/bin/node /usr/local/bin/node
COPY --from=kordoc /opt/kordoc /opt/kordoc

# node: libstdc++ / opencv·docling: libglib, libgl, libgomp
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 libglib2.0-0 libgl1 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    KORDOC_CLI=/opt/kordoc/dist/cli.js

WORKDIR /app

# 의존성 먼저 설치 (코드만 바뀌면 이 층은 캐시 재사용)
# --no-cache: uv 다운로드 캐시(수 GB)를 이미지에 남기지 않음
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
