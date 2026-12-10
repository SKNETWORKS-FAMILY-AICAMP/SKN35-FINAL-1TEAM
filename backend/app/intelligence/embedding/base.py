from typing import Protocol


class Embedder(Protocol):
    name: str
    dim: int
    revision: str
    normalize: bool
    max_input_tokens: int

    def count_tokens(self, text: str) -> int: ...

    # 문서 조각들 → 벡터들
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    # 질문 하나 → 벡터 하나
    def embed_query(self, text: str) -> list[float]: ...


def embedding_configuration(name: str, dim: int, revision: str, normalize: bool) -> str:
    # Bump encode when the same input and checkpoint can produce a different vector.
    return f"{name}|dim={dim}|rev={revision}|norm={normalize}|encode=2"


def configuration_of(embedder: Embedder) -> str:
    """벡터가 달라지는 조건. 하나라도 바뀌면 기존 임베딩을 재사용하지 않는다."""
    return embedding_configuration(embedder.name, embedder.dim, embedder.revision, embedder.normalize)
