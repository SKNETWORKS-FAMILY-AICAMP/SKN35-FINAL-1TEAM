"""영향 팀 판정 + 3줄 요약. analyze_version이 분석을 COMPLETED로 쓴 직후 등록한다 (default 큐).

judge_impact(analysis_id)
    분석 기록(documents:analysis:{id})의 result.changes(변경 행)와 impact_input(팀 정보)을 읽어
    영향 팀 판정(app/intelligence/judge)과 요약(app/intelligence/summary)을 돌리고, 같은 기록의 impact만 바꾼다.
    impact 형식은 API(DocumentImpactResult)에 맞춘다:
        {"summary": [3줄], "impactTeams": [{"name", "checked", "confidence": 높음|보통|낮음, "reason"}], "placeholder": false}
    판정은 team_id·확신도 '중간'으로 답하므로 여기서 팀 이름·'보통'으로 바꾼다 (판정 모듈·API·프론트는 그대로).

    백엔드가 분석 시작 때 기록에 넣어 주는 impact_input (워커는 DB를 읽지 않는다):
        document_name, owner_team_id(팀 없는 PM 문서면 null), document_team_private
        teams: [{"team_id", "name", "description", "keywords"}]                      프로젝트의 모든 팀
        team_documents: [{"team_id", "name", "storage_key", "file_hash", "team_private"}]  팀 소유 HEAD 문서 (바뀐 문서 제외)

임베딩·참조 관계(판정 재료 5~7)는 아직 없어서 넘기지 않는다. 생기면 build_judge_input(signals=...)에 넣으면 된다.

실패 처리 (놓치는 것보다 괜한 알림이 낫다, 기획서 6-5):
    판정 실패·키 없음 → 판정할 팀 모두 '영향 있음·확신도 낮음' + 직접 확인 문구
    요약 실패·키 없음 → 빈 요약 (승인 화면에서 제출자가 직접 쓸 수 있다)
    LLM 일시 오류(연결·속도 제한·서버 오류)는 두 번까지 다시 시도한 뒤 위처럼 둔다.
"""

import json
import logging
from functools import lru_cache

import openai

from app.core.config import settings
from app.intelligence.judge.inputs import (
    EntityRef,
    Team,
    TeamDocument,
    build_judge_input,
)
from app.intelligence.judge.llm import judge
from app.intelligence.summary.llm import build_summary_input, summarize
from app.pipeline.diff.diff import diff_documents, to_rows
from app.pipeline.entities.extract import extract_entities
from app.pipeline.models import BlockKind, ParsedDocument
from app.storage import get_storage
from app.worker.celery_app import DEFAULT_QUEUE, celery_app
from app.worker.parsed_cache import SourceFile, get_prepared
from app.worker.tasks.documents import analysis_key, get_sync_redis, update_record

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gpt-5-mini"
DEFAULT_TIMEOUT_SECONDS = 60.0
LLM_RETRIES = 2
# 판정 모듈은 '중간', API·화면은 '보통'
CONFIDENCE_TO_API = {"높음": "높음", "중간": "보통", "낮음": "낮음"}
FAILED_REASON = "자동 판정을 하지 못해 놓치지 않도록 영향 있음으로 두었습니다. 직접 확인해 주세요."
NO_KEY_REASON = "자동 판정이 설정되지 않아 놓치지 않도록 영향 있음으로 두었습니다. 직접 확인해 주세요."
# 팀 문서 구조(outline): 제목 몇 개를 이은 글. 길면 문제지가 커지므로 자른다
OUTLINE_HEADINGS = 15
OUTLINE_CHARS = 300
# 새 문서는 비교할 HEAD가 없어 내용 전체가 '추가'다. 판정·요약 입력이 너무 커지지 않게 앞쪽만 쓴다
NEW_DOCUMENT_ROWS = 80
TRANSIENT_ERRORS = (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)


@lru_cache(maxsize=1)
def get_llm_client() -> openai.OpenAI | None:
    if not settings.OPENAI_API_KEY:
        return None
    timeout = float(settings.LLM_TIMEOUT_SECONDS or DEFAULT_TIMEOUT_SECONDS)
    # 다시 시도는 Celery가 한다 (SDK 기본 재시도는 끈다)
    return openai.OpenAI(api_key=settings.OPENAI_API_KEY, timeout=timeout, max_retries=0)


def model_name(configured: str) -> str:
    """설정한 모델 이름. 비었거나 API 키처럼 보이면(sk-로 시작) 기본 모델을 쓴다.
    키를 모델 자리에 잘못 넣으면 그 값이 요청·오류 문구·로그에 그대로 찍히므로 여기서 막는다 (값은 로그에 남기지 않는다)."""
    value = (configured or "").strip()
    if value.startswith("sk-"):
        logger.error("LLM 모델 설정에 API 키로 보이는 값이 있어 기본 모델(%s)을 씁니다. .env를 확인하세요.", DEFAULT_MODEL)
        return DEFAULT_MODEL
    return value or DEFAULT_MODEL


def outline(doc: ParsedDocument) -> str:
    """문서 구조: 제목을 문서 순서대로 이은 글 (LLM 요약이 아니다, judge/inputs.TeamDocument)."""
    seen: list[str] = []
    for block in doc.blocks:
        title = block.text.strip()
        if block.kind == BlockKind.HEADING and title and title not in seen:
            seen.append(title)
        if len(seen) >= OUTLINE_HEADINGS:
            break
    text = ", ".join(seen)
    return text if len(text) <= OUTLINE_CHARS else text[:OUTLINE_CHARS] + "…"


def entity_refs(doc: ParsedDocument) -> tuple[EntityRef, ...]:
    """팀 문서 속 산출물 ID와 자리 (같은 ID·같은 자리는 한 번만)."""
    refs = {(e.id, e.location): EntityRef(e.id, e.location) for e in extract_entities(doc)}
    return tuple(refs.values())


def _team_documents(info: dict) -> dict[int, list[TeamDocument]]:
    """팀별 HEAD 문서. 파싱 캐시를 쓰고, 없으면 파싱해서 캐시에 남긴다. 읽지 못한 문서는 빼고 계속한다."""
    storage = get_storage()
    by_team: dict[int, list[TeamDocument]] = {}
    for item in info.get("team_documents", []):
        try:
            prepared = get_prepared(
                storage, SourceFile(item["storage_key"], item.get("file_hash")),
                submitted=False, label=item["name"],
            )
        except Exception:
            logger.warning("판정용 팀 문서를 읽지 못해 뺍니다: %s", item.get("storage_key"), exc_info=True)
            continue
        doc = prepared.document
        by_team.setdefault(item["team_id"], []).append(TeamDocument(
            name=item["name"],
            outline=outline(doc),
            entities=entity_refs(doc),
            team_private=bool(item.get("team_private")),
        ))
    return by_team


def _rows(record: dict) -> list[dict]:
    """판정·요약에 넣을 변경 행. 새 문서(HEAD 없음)는 빈 문서와 비교해 내용 전체를 '추가'로 만든다."""
    rows = list(record["result"].get("changes") or [])
    if rows or record.get("head"):
        return rows
    new = get_prepared(get_storage(), SourceFile(record["file_path"], record.get("file_hash")), submitted=True)
    empty = ParsedDocument(blocks=(), source_format=new.document.source_format)
    return to_rows(diff_documents(empty, new.document), include_meta=False)[:NEW_DOCUMENT_ROWS]


def _candidates(info: dict) -> list[dict]:
    """판정 대상 팀 (소유 팀 제외). '팀 내부' 문서면 다른 팀에 알리지 않으므로 없다 (IMP-06)."""
    if info.get("document_team_private"):
        return []
    owner = info.get("owner_team_id")
    return [team for team in info.get("teams", []) if team["team_id"] != owner]


def fallback_teams(info: dict, reason: str) -> list[dict]:
    return [
        {"name": team["name"], "checked": True, "confidence": "낮음", "reason": reason}
        for team in _candidates(info)
    ]


def _judge(info: dict, rows: list[dict], client: openai.OpenAI) -> tuple[list[dict], dict]:
    documents = _team_documents(info)
    teams = {
        team["team_id"]: Team(
            team_id=team["team_id"],
            name=team["name"],
            description=team.get("description") or "",
            keywords=tuple(team.get("keywords") or ()),
            documents=tuple(documents.get(team["team_id"], ())),
        )
        for team in info.get("teams", [])
    }
    owner = teams.get(info.get("owner_team_id"))
    problem = build_judge_input(
        document_name=info.get("document_name", ""),
        owner_team=owner,
        rows=rows,
        teams=teams.values(),
        document_team_private=bool(info.get("document_team_private")),
    )
    model = model_name(settings.LLM_FLAGSHIP_MODEL)
    result = judge(problem, client=client, model=model)
    impact_teams = [
        {
            "name": teams[item.team_id].name,
            "checked": item.affected,
            "confidence": CONFIDENCE_TO_API[item.confidence],
            "reason": item.reason,
        }
        for item in result.output.teams
    ]
    log = {
        "model": result.model,
        "prompt_version": result.prompt_version,
        "prompt_hash": result.prompt_hash,
        "calls": result.calls,
        "latency_ms": result.latency_ms,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "fallback_team_ids": list(result.fallback_team_ids),
    }
    return impact_teams, log


def _summarize(info: dict, rows: list[dict], is_new: bool, client: openai.OpenAI) -> tuple[list[str], dict]:
    problem = build_summary_input(document_name=info.get("document_name", ""), is_new=is_new, rows=rows)
    result = summarize(problem, client=client, model=model_name(settings.LLM_SUMMARY_MODEL))
    log = {
        "model": result.model,
        "prompt_version": result.prompt_version,
        "latency_ms": result.latency_ms,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
    }
    return result.lines, log


def _store(analysis_id: int, impact: dict, log: dict) -> bool:
    def change(record):
        if not record.get("impact", {}).get("placeholder", True):
            return None  # 이미 판정이 끝났다 (중복 실행)
        record["impact"] = impact
        record["impact_log"] = log  # 추론 로그용 (모델·프롬프트 버전·토큰). 화면 응답에는 나가지 않는다
        return record

    return update_record(get_sync_redis(), analysis_key(analysis_id), change) is not None


@celery_app.task(bind=True, name="impact.judge", queue=DEFAULT_QUEUE)
def judge_impact(self, analysis_id: int) -> str:
    """판정·요약해 impact를 채운다. 결과 상태(COMPLETED·SKIPPED·MISSING)를 돌려준다."""
    raw = get_sync_redis().get(analysis_key(analysis_id))
    if raw is None:
        return "MISSING"
    record = json.loads(raw)
    if record.get("result", {}).get("status") != "COMPLETED":
        return "SKIPPED"  # 분석이 끝나지 않았거나 실패 → 승인 요청을 할 수 없으니 판정하지 않는다
    if not record.get("impact", {}).get("placeholder", True):
        return "SKIPPED"

    info = record.get("impact_input") or {}
    is_new = not record.get("head")
    client = get_llm_client()
    log: dict = {}
    try:
        rows = _rows(record)
    except Exception:
        logger.exception("판정용 변경 행을 만들지 못했습니다: analysis_id=%s", analysis_id)
        rows = []

    if client is None:
        logger.warning("OPENAI_API_KEY가 없어 판정·요약을 건너뜁니다: analysis_id=%s", analysis_id)
        impact_teams, summary = fallback_teams(info, NO_KEY_REASON), []
        log["error"] = "no_api_key"
    else:
        try:
            impact_teams, log["judge"] = _judge(info, rows, client)
        except TRANSIENT_ERRORS as exc:
            if self.request.retries < LLM_RETRIES:
                raise self.retry(exc=exc, countdown=5 * (self.request.retries + 1)) from exc
            logger.exception("영향 팀 판정 실패: analysis_id=%s", analysis_id)
            impact_teams, log["judge_error"] = fallback_teams(info, FAILED_REASON), type(exc).__name__
        except Exception as exc:  # SoftTimeLimitExceeded 포함
            logger.exception("영향 팀 판정 실패: analysis_id=%s", analysis_id)
            impact_teams, log["judge_error"] = fallback_teams(info, FAILED_REASON), type(exc).__name__
        try:
            summary, log["summary"] = _summarize(info, rows, is_new, client)
        except Exception as exc:  # SoftTimeLimitExceeded 포함
            logger.exception("요약 실패: analysis_id=%s", analysis_id)
            summary, log["summary_error"] = [], type(exc).__name__

    impact = {"summary": summary, "impactTeams": impact_teams, "placeholder": False}
    return "COMPLETED" if _store(analysis_id, impact, log) else "SKIPPED"
