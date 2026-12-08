from sentence_transformers import SentenceTransformer
# uv add sentence-transformers

class BgeM3Embedder:
    name = "bge-m3"
    dim = 1024

    def __init__(self, device: str = "cpu") -> None:
        self._model = SentenceTransformer("BAAI/bge-m3", device=device)

    def _encode(self, texts: list[str]) -> list[list[float]]:
        # 정규화하면 Cosine과 Dot의 순위가 같아진다
        return self._model.encode(
            texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False
        ).tolist()

    # bge-m3는 문서·질문 접두어가 없다
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([text])[0]