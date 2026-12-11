"""bge-m3 임베더. 문서·질문 접두어가 없다."""

from app.core.config import EMBEDDING_DIMS
from app.intelligence.embedding.factory import LOCAL_CHECKPOINTS
from app.intelligence.embedding.sentence_transformer import SentenceTransformerEmbedder


class BgeM3Embedder(SentenceTransformerEmbedder):
    name = "bge-m3"  # chunk.py의 MODEL_LIMITS 키와 같아야 한다
    dim = EMBEDDING_DIMS[name]
    checkpoint = LOCAL_CHECKPOINTS[name]
