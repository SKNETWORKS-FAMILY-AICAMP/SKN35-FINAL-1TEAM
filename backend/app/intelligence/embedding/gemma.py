"""EmbeddingGemma 임베더. 접근 승인이 필요한 모델이라 HF_TOKEN(또는 huggingface-cli login)이 있어야 내려받는다."""

from app.core.config import EMBEDDING_DIMS
from app.intelligence.embedding.factory import LOCAL_CHECKPOINTS
from app.intelligence.embedding.sentence_transformer import SentenceTransformerEmbedder


class GemmaEmbedder(SentenceTransformerEmbedder):
    name = "embeddinggemma"  # chunk.py의 MODEL_LIMITS 키와 같아야 한다
    dim = EMBEDDING_DIMS[name]
    checkpoint = LOCAL_CHECKPOINTS[name]
    query_prefix = "task: search result | query: "  # 모델 카드의 검색용 질문 접두어
