from typing import Protocol


class Embedder(Protocol):
    dim: int
    revision: str
    max_input_tokens: int

    def count_tokens(self, text: str) -> int: ...

    # 문서 조각들 → 벡터들
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    # 질문 하나 → 벡터 하나
    def embed_query(self, text: str) -> list[float]: ...
