"""OpenAI 임베딩 (text-embedding-3-small, API 호출). 1536차원, 문서·질문 접두어 없음.

파일 이름이 openai.py여도 절대 경로 import라 SDK(openai 패키지)와 충돌하지 않는다.
"""

import tiktoken
from openai import OpenAI

from app.core.config import EMBEDDING_DIMS

BATCH = 100  # 한 번에 보내는 문장 수. API 한도(2048개)보다 훨씬 작게 잡는다


class OpenAIEmbedder:
    name = "text-embedding-3-small"  # chunk.py의 MODEL_LIMITS 키와 같아야 한다
    dim = EMBEDDING_DIMS[name]  # 모델 기본 길이 (core/config.py)
    normalize = True  # API가 길이 1로 정규화해서 돌려준다
    max_input_tokens = 8191

    def __init__(self, api_key: str, revision: str = "api") -> None:
        if not api_key:
            raise ValueError("OPENAI_API_KEY가 비어 있습니다.")
        self.revision = revision
        self._client = OpenAI(api_key=api_key, timeout=60)

    def count_tokens(self, text: str) -> int:
        return len(tiktoken.get_encoding("cl100k_base").encode_ordinary(text))

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            batch = texts[i:i + BATCH]
            response = self._client.embeddings.create(model=self.name, dimensions=self.dim, input=batch)
            ordered = sorted(response.data, key=lambda item: item.index)
            if [item.index for item in ordered] != list(range(len(batch))):
                raise ValueError("OpenAI 응답의 입력 인덱스가 배치와 일치하지 않습니다.")
            vectors.extend(item.embedding for item in ordered)
        return vectors

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([text])[0]
