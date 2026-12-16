FROM scratch AS pg-search-amd64
ADD --checksum=sha256:cacba2397c7dc9410a07f65a33f6c1eebb5b93702e27a43adee64969dd3c9358 https://github.com/paradedb/paradedb/releases/download/v0.27.2/postgresql-16-pg-search_0.27.2-1PARADEDB-bookworm_amd64.deb /pg-search.deb

FROM scratch AS pg-search-arm64
ADD --checksum=sha256:523439a08b225f7f854d5e290377b4ae62ef3ad46a0baf397f0ab2d318b559ee https://github.com/paradedb/paradedb/releases/download/v0.27.2/postgresql-16-pg-search_0.27.2-1PARADEDB-bookworm_arm64.deb /pg-search.deb

ARG TARGETARCH
FROM pg-search-${TARGETARCH} AS pg-search

# Keep the existing PostgreSQL, pgvector and Debian base for existing volumes.
FROM pgvector/pgvector:0.8.7-pg16
RUN --mount=from=pg-search,source=/pg-search.deb,target=/tmp/pg-search.deb \
    apt-get update \
    && apt-get install -y --no-install-recommends /tmp/pg-search.deb \
    && rm -rf /var/lib/apt/lists/*

CMD ["postgres", "-c", "shared_preload_libraries=pg_search"]
