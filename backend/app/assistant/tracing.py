from __future__ import annotations

import logging
import os

from langsmith import utils as langsmith_utils

from app.assistant.prompts import (
    ANSWER_PROMPT_VERSION,
    DECIDE_PROMPT_VERSION,
    PROMPT_VERSION,
    REWRITE_PROMPT_VERSION,
)
from app.core.config import settings

logger = logging.getLogger(__name__)

RUN_NAME = "assistant"
PROMPT_VERSIONS = {
    "route": PROMPT_VERSION,
    "decide": DECIDE_PROMPT_VERSION,
    "answer": ANSWER_PROMPT_VERSION,
    "rewrite": REWRITE_PROMPT_VERSION,
}


def configure_tracing(*, force: bool = False) -> bool:
    """설정을 langsmith가 읽는 환경변수로 넘긴다. 우리 설정은 .env를 읽기만 하고 os.environ에 넣지 않기 때문이다.
    force는 평가 스크립트의 --trace (LANGSMITH_TRACING=false여도 켠다). 켰으면 True."""
    if not (settings.LANGSMITH_TRACING or force):
        return False
    if not settings.LANGSMITH_API_KEY:
        logger.warning(
            "LANGSMITH_TRACING이 켜져 있지만 LANGSMITH_API_KEY가 없어 챗봇 추적을 켜지 않습니다."
        )
        return False
    os.environ["LANGSMITH_TRACING"] = "true"
    os.environ["LANGSMITH_API_KEY"] = settings.LANGSMITH_API_KEY
    os.environ["LANGSMITH_PROJECT"] = settings.LANGSMITH_PROJECT
    # langsmith는 환경변수를 처음 읽을 때 캐시한다: 그 전에 읽혔어도 새 값을 쓰게 비운다
    langsmith_utils.get_env_var.cache_clear()
    langsmith_utils.get_tracer_project.cache_clear()
    logger.info(
        "챗봇 추적을 켰습니다 (LangSmith 프로젝트 %s).", settings.LANGSMITH_PROJECT
    )
    return True


def run_config(
    *,
    mode: str,
    user_id: int,
    project_id: int,
    history_turns: int,
    recursion_limit: int,
) -> dict:
    """그래프 실행 정보: LangSmith에서 이름·태그·메타데이터로 거른다 (추적이 꺼져 있으면 쓰이지 않는다)."""
    return {
        "recursion_limit": recursion_limit,
        "run_name": RUN_NAME,
        "tags": [RUN_NAME, mode],
        "metadata": {
            "user_id": user_id,
            "project_id": project_id,
            "history_turns": history_turns,
            "prompt_versions": PROMPT_VERSIONS,
        },
    }


def llm_inputs(drop: tuple[str, ...] = ("client", "on_delta")):
    """@traceable 입력에서 기록할 필요 없는 인자(OpenAI 클라이언트·스트림 콜백)를 뺀다."""

    def process(inputs: dict) -> dict:
        return {key: value for key, value in inputs.items() if key not in drop}

    return process


def search_inputs(inputs: dict) -> dict:
    """검색 입력: DB 세션·사용자 객체 대신 질문과 범위만."""
    user = inputs.get("user")
    return {
        "question": inputs.get("question"),
        "project_id": inputs.get("project_id"),
        "user_id": getattr(user, "user_id", None),
        "limit": inputs.get("limit"),
    }


def search_outputs(outputs) -> dict:
    """검색 결과를 LangSmith 문서 목록 모양(retriever)으로. 본문·문서 이름·구간·점수."""
    hits = outputs.get("output", outputs) if isinstance(outputs, dict) else outputs
    return {
        "documents": [
            {
                "type": "Document",
                "page_content": hit["text"],
                "metadata": {
                    "document": hit["document_name"],
                    "version": hit["version_number"],
                    "heading": hit["heading"],
                    # 낱말로 찾은 문단에는 임베딩 유사도가 없다
                    "rerank_score": hit.get("rerank_score"),
                    "similarity": hit.get("similarity"),
                },
            }
            for hit in hits or []
        ]
    }


def flush_traces() -> None:
    """스크립트가 끝나기 전에 아직 보내지 않은 트레이스를 보낸다 (API 서버는 백그라운드로 보내므로 필요 없다)."""
    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langsmith.run_trees import get_cached_client

    wait_for_all_tracers()
    get_cached_client().flush()
