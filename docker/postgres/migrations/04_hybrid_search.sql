BEGIN;

CREATE EXTENSION IF NOT EXISTS pg_search;

-- The stored chunk already contains its heading. Lindera tokenizes stored
-- text and queries inside PostgreSQL, including chunks indexed before rollout.
CREATE INDEX IF NOT EXISTS ix_chunk_bm25 ON document_chunk
    USING paradedb (chunk_id, (text::pdb.lindera('korean')));

COMMIT;
