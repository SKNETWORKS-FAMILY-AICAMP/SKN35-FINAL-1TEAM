"""EmbeddingGemma 임베더. 접근 승인이 필요한 모델이라 HF_TOKEN(또는 huggingface-cli login)이 있어야 내려받는다."""

from huggingface_hub import try_to_load_from_cache
from huggingface_hub.constants import HF_HUB_OFFLINE
from sentence_transformers import SentenceTransformer

from app.core.config import EMBEDDING_DIM
from app.intelligence.embedding.factory import CHECKPOINT

BATCH = 16  # 한 번에 모델에 넣는 문장 수. 크게 잡으면 CPU 메모리를 많이 쓴다
QUERY_PREFIX = "task: search result | query: "  # 모델 카드의 검색용 질문 접두어


class GemmaEmbedder:
    dim = EMBEDDING_DIM

    def __init__(self, device: str, revision: str) -> None:
        self.revision = revision
        # 이 리비전을 이미 받았으면 HF에 확인 요청을 보내지 않는다 (사내망 SSL 오류면 재시도로 첫 질문이 늦어진다)
        cached = isinstance(try_to_load_from_cache(CHECKPOINT, "model.safetensors", revision=revision), str)
        self._model = SentenceTransformer(
            CHECKPOINT, device=device, revision=revision, local_files_only=HF_HUB_OFFLINE or cached,
        )
        self.max_input_tokens = self._model.max_seq_length
        if not self.max_input_tokens or self._model.tokenizer is None:
            raise ValueError("임베딩 모델의 토크나이저 또는 입력 상한을 확인할 수 없습니다.")

    def count_tokens(self, text: str) -> int:
        return len(self._model.tokenizer.encode(text, add_special_tokens=True, truncation=False, verbose=False))

    def _encode(self, texts: list[str]) -> list[list[float]]:
        # 길이 1로 맞추면 Cosine과 Dot의 순위가 같아진다
        return self._model.encode(
            texts, prompt="", batch_size=BATCH, normalize_embeddings=True, show_progress_bar=False
        ).tolist()

    # 문서 접두어는 chunk.document_input()이 이미 붙여서 넘기므로 여기서 또 붙이지 않는다
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([QUERY_PREFIX + text])[0]
