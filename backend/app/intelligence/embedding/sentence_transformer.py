"""sentence-transformers로 도는 로컬 임베더의 공통 부분 (bge-m3, EmbeddingGemma)."""

from huggingface_hub.constants import HF_HUB_OFFLINE
from sentence_transformers import SentenceTransformer

BATCH = 16  # 한 번에 모델에 넣는 문장 수. 크게 잡으면 CPU 메모리를 많이 쓴다


class SentenceTransformerEmbedder:
    # 아래 네 값은 모델별 클래스가 채운다
    name: str
    dim: int  # 모델이 내는 벡터 길이 (core/config.py의 EMBEDDING_DIMS)
    checkpoint: str  # HuggingFace 모델 이름
    query_prefix = ""  # 질문 앞에 붙일 모델 전용 접두어 (없으면 빈 문자열)
    normalize = True  # 길이 1로 맞추면 Cosine과 Dot의 순위가 같아진다

    def __init__(self, device: str, revision: str) -> None:
        self.revision = revision
        self._model = SentenceTransformer(
            self.checkpoint, device=device, revision=revision, local_files_only=HF_HUB_OFFLINE,
        )
        self.max_input_tokens = self._model.max_seq_length
        if not self.max_input_tokens or self._model.tokenizer is None:
            raise ValueError("임베딩 모델의 토크나이저 또는 입력 상한을 확인할 수 없습니다.")

    def count_tokens(self, text: str) -> int:
        return len(self._model.tokenizer.encode(text, add_special_tokens=True, truncation=False, verbose=False))

    def _encode(self, texts: list[str]) -> list[list[float]]:
        return self._model.encode(
            texts, prompt="", batch_size=BATCH, normalize_embeddings=self.normalize, show_progress_bar=False
        ).tolist()

    # 문서 접두어는 chunk.document_input()이 이미 붙여서 넘기므로 여기서 또 붙이지 않는다
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self.query_prefix + text])[0]
