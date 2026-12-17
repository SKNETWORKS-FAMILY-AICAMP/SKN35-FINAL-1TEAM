"""BM25 점수순으로 후보를 조회한다."""

from sqlalchemy import Text, func, literal

from app.documents.models import DocumentChunk


async def search_keyword(db, query, query_text: str, limit: int):
    # ||| 는 사용자 텍스트를 검색 문법으로 파싱하지 않는다.
    query = query.where(DocumentChunk.text.bool_op("|||")(literal(query_text, Text())))
    query = query.order_by(func.pdb.score(DocumentChunk.chunk_id).desc(), DocumentChunk.chunk_id)
    return (await db.execute(query.limit(limit))).all()
