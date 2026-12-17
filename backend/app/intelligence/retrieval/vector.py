"""벡터 거리순으로 후보를 조회한다."""

from sqlalchemy import text


async def search_vector(db, query, distance, limit):
    # HNSW 인덱스는 먼저 가까운 후보(ef_search개)를 고른 뒤 조건으로 거른다. 조건에 맞는 게 적으면 limit보다 적게 나온다.
    # iterative_scan을 켜면 모자랄 때 후보를 더 찾는다 (pgvector 0.8+, 이 트랜잭션에만 적용).
    # relaxed_order는 순서가 살짝 어긋날 수 있어 아래에서 거리로 다시 정렬한다.
    if (await db.connection()).dialect.name == "postgresql":
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    rows = (await db.execute(query.order_by(distance).limit(limit))).all()
    return sorted(rows, key=lambda row: (row.distance, row.chunk_id))
