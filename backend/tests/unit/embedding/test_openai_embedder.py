import json

import httpx
import pytest
from openai import OpenAI

from app.intelligence.embedding import openai


def test_openai_batch_requests_dimensions_and_rejects_duplicate_indices(monkeypatch):
    indices = [1, 0]

    def respond(request):
        body = json.loads(request.content)
        assert body["input"] == ["first", "second"]
        assert body["dimensions"] == 1536
        return httpx.Response(200, json={
            "data": [{"index": index, "embedding": [float(index)], "object": "embedding"} for index in indices],
            "model": body["model"],
            "object": "list",
            "usage": {"prompt_tokens": 2, "total_tokens": 2},
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: OpenAI(
            **kwargs, base_url="https://embedding.test", http_client=http_client,
        ))
        embedder = openai.OpenAIEmbedder("test-key")
        assert embedder.embed_documents(["first", "second"]) == [[0.0], [1.0]]
        indices[:] = [0, 0]
        with pytest.raises(ValueError, match="인덱스"):
            embedder.embed_documents(["first", "second"])
