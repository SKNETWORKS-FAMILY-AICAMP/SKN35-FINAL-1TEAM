"""RUN_REAL_EMBEDDERS=1로 켜는 실제 모델 통합 검사."""

import os

import numpy as np
import pytest

from app.core.config import EMBEDDING_DIMS
from app.intelligence.embedding.factory import get_embedder
from app.pipeline.chunking.chunk import build_chunks, document_input
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument

DOCS = ["로그인 화면에서 이메일과 비밀번호를 입력해 인증한다.", "결제 모듈은 카드사 API로 승인 요청을 보낸다.",
        "회원 탈퇴 시 개인정보는 30일 뒤 파기한다."]
QUERY = "사용자는 어떻게 로그인하나요?"


@pytest.mark.skipif(os.environ.get("RUN_REAL_EMBEDDERS") != "1", reason="실제 모델 검사는 명시적으로 실행")
@pytest.mark.parametrize("name", list(EMBEDDING_DIMS))
def test_real_embedder_shape_norm_and_ranking(name):
    e = get_embedder(name)
    docs = np.array(e.embed_documents([document_input(name, d) for d in DOCS]))
    q = np.array(e.embed_query(QUERY))
    assert docs.shape == (3, EMBEDDING_DIMS[name]) and q.shape == (EMBEDDING_DIMS[name],)
    assert e.dim == EMBEDDING_DIMS[name] and e.name == name
    assert np.allclose(np.linalg.norm(docs, axis=1), 1.0, atol=1e-3)  # 정규화된 벡터
    assert int((docs @ q).argmax()) == 0  # 로그인 질문 → 로그인 문서
    document = ParsedDocument((Block(BlockKind.PARAGRAPH, Location(index=1), DOCS[0] * 300),), "txt")
    chunks = build_chunks(document, {name: e.count_tokens}, mask_key="test-only")
    assert len(chunks) > 1 and all(chunk.token_counts[name] <= min(1024, e.max_input_tokens) for chunk in chunks)
