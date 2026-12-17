"""Integration checks against a disposable copy of the local RAG fixture DB."""

import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.intelligence.retrieval.hybrid_search import search_chunks
from app.organizations.models import User


@pytest.mark.asyncio
async def test_hybrid_search_uses_index_and_respects_permissions_and_version_scope():
    url = os.getenv("RAG_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RAG_TEST_DATABASE_URL must point to a disposable copy of the local fixture DB")

    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as db:
            chunk_id, vector_data, revision = (await db.execute(text(
                """
                SELECT chunk_id, embedding::text, model_revision
                FROM document_chunk
                WHERE version_id = 5 AND strpos(text, '변경 ID: CHG-005') > 0
                """
            ))).one()
            vector = list(map(float, vector_data.strip("[]").split(",")))
            # The transaction rolls back all fixture changes.
            await db.execute(text("UPDATE document_version SET document_grade='TEAM_PRIVATE' WHERE version_id=5"))
            owner = User(user_id=13, company_id=5)
            other_team = User(user_id=15, company_id=5)
            other_company = User(user_id=2, company_id=3)
            kwargs = dict(project_id=4, revision=revision, query_text="CHG-005 변경 승인", version_ids=[5])

            hits = await search_chunks(db, vector, user=owner, **kwargs)
            assert hits[0].chunk_id == chunk_id
            assert hits[0].hybrid_score == pytest.approx(1 / 61)
            assert hits[0].similarity == pytest.approx(1)
            vector_only = await search_chunks(db, vector, user=owner, **(kwargs | {"query_text": " "}))
            assert vector_only[0].chunk_id == chunk_id
            assert vector_only[0].hybrid_score is None
            assert await search_chunks(db, vector, user=other_team, **kwargs) == []
            assert await search_chunks(db, vector, user=other_company, **kwargs) == []

            # Retain the approved version as history and remove it from the HEAD scope.
            await db.execute(text("UPDATE document SET head_version_id=NULL WHERE document_id=3"))
            assert await search_chunks(db, vector, user=owner, **kwargs) == []
            approved = await search_chunks(db, vector, user=owner, scope="approved", **kwargs)
            assert approved[0].chunk_id == chunk_id
            assert approved[0].is_head is False
            assert approved[0].same_text_versions == (approved[0].version_number,)
            await db.execute(text("UPDATE document SET is_deleted='Y' WHERE document_id=3"))
            assert await search_chunks(db, vector, user=owner, scope="approved", **kwargs) == []
    finally:
        await engine.dispose()
