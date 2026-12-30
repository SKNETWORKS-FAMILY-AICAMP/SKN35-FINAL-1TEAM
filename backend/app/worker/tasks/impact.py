"""영향 팀 판정·3줄 요약. analyze_version이 분석을 COMPLETED로 쓴 직후 두 작업을 차례로 등록한다 (default 큐).

summarize_impact(analysis_id)  "impact.summarize"   ~7초 (추론 minimal). 먼저 등록해 판정보다 먼저 화면에 뜬다
judge_impact(analysis_id)      "impact.judge"       ~20초 (팀 문서 읽기 + LLM, 추론 medium)
    둘 다 분석 기록(documents:analysis:{id})의 result.changes(변경 행)를 읽고, 같은 기록의 impact에서 자기 칸만 바꾼다.
    서로의 결과는 쓰지 않으므로 순서가 바뀌거나 동시에 돌아도 된다 (update_record가 WATCH로 겹쳐 쓰기를 막는다).
    impact 형식은 API(DocumentImpactResult)에 맞춘다:
        {"summary": [3줄], "summaryReady": bool,
         "impactTeams": [{"name", "checked", "confidence": 높음|보통|낮음|null, "reason"}], "teamsReady": bool,
         "teamsError": null | "failed" | "not_configured",
         "placeholder": 둘 중 하나라도 안 끝났으면 true}
    판정은 team_id·확신도 '중간'으로 답하므로 여기서 팀 이름·'보통'으로 바꾼다 (판정 모듈·API·프론트는 그대로).

    백엔드가 분석 시작 때 기록에 넣어 주는 impact_input (워커는 DB를 읽지 않는다):
        document_name, owner_team_id(팀 없는 PM 문서면 null), document_team_private
        teams: [{"team_id", "name", "description", "keywords"}]                      프로젝트의 모든 팀
        team_documents: [{"team_id", "name", "storage_key", "file_hash", "team_private"}]  팀 소유 HEAD 문서 (바뀐 문서 제외)
        alert_history: 승인된 앞선 변경과 그때 팀마다 확정한 알림 (4-6, 형식은 worker/judge_materials.py). 비면 재료를 끈다

판정 재료 5(참조 경로)는 worker/reference_signals.py가 팀 HEAD 문서와 바뀐 문서(제출본 + HEAD)의 엔티티로 그 자리에서 계산한다.
판정 재료 6(관련 문단)은 worker/related_paragraphs.py가 다른 팀 HEAD 문서의 청크(승인 때 저장)를 검색해 채운다.
이번 제출의 임베딩을 기다릴 필요는 없다. 둘 다 실패하면 그 재료 없이 판정한다 (log["references"]·log["related"]에 이유).
팀 문서는 한 번만 읽어(_load_team_documents) 목차·공유 ID·참조 경로에 같이 쓴다.
재료 7(과거 기록)은 아직 없다.
5단계 새 재료(4-2ⓐ~4-7)는 judge/materials.ENABLED에서 켠 것만 worker/judge_materials.py가 모은다. 운영은 v_final + 개선 수정 1·2·3 (26.12.28).

실패 처리:
    판정 실패·키 없음·변경 행을 못 만듦 → teamsError("failed"·"not_configured")를 남기고, 후보 팀은 모두
        체크 해제·확신도 없음(null)으로 둔다. AI 판정이 아니므로 '영향 있음'으로 채우지 않는다 (26.12.17 변경).
        제출자는 다시 시도(POST .../impact/{id}/retry)하거나 팀을 직접 고른다. 팀 0개로 보내려면
        "영향 팀 없음"을 직접 확인해야 한다 (documents/service.request_document_approval) → 놓침은 사람이 막는다.
    바뀐 내용이 정말 없음(변경 행 0건) → LLM을 부르지 않고 모든 팀 '영향 없음'
    요약 실패·키 없음 → 빈 요약 (승인 화면에서 제출자가 직접 쓸 수 있다)
    LLM 일시 오류(연결·속도 제한·서버 오류)는 두 번까지 다시 시도한 뒤 위처럼 둔다.
    응답 시간 초과는 다시 시도하지 않는다. 같은 입력이면 다시 보내도 또 넘겨서 시간만 세 배로 든다.

추론 정도(reasoning effort): gpt-5 계열 기본값(medium)은 판정 한 번에 86초가 걸려 시간 제한을 넘긴다.
    12/9 같은 문서(새 문서 80행)로 잰 값 — 판정: medium 86초 / low 38초(판정 같음) / minimal 24초(팀 판정이 뒤집힘)
                                         요약: medium 26초 / minimal 7초(내용 같음)
    그래서 판정은 low, 요약은 minimal. 판정 모듈(judge/llm.py)은 그대로 두고 여기서 클라이언트에 끼워 넣는다.
    12/13 gpt-5-mini 폐기(404) → 판정 gpt-6.1-terra·요약 gpt-6-luna (A 평가셋 6개 모델 비교, 재현율 우선).
    gpt-5.1 이후·gpt-6 계열은 minimal을 받지 않아(400) 요약은 none(추론 없음)으로 바꿨다.
    12/29 판정 기본값을 D 최종 평가 설정인 gpt-6-luna·medium으로 바꿨다 (판정 p50 12.2초·p95 19.8초).
    모델·추론 정도는 .env(LLM_FLAGSHIP_MODEL·LLM_SUMMARY_MODEL·LLM_*_REASONING_EFFORT), 기본값은 core/config.py.
"""

import logging
import re
import time
from dataclasses import replace
from datetime import UTC, datetime
from functools import lru_cache, partial
from types import SimpleNamespace
from uuid import uuid4

import openai

from app.core.config import Settings, settings
from app.core.document_workflow import (
    IMPACT_TASK,
    SUMMARY_TASK,
    impact_generation,
    impact_ready,
    is_minor,
    stored_change_rows,
)
from app.core.enums import AnalysisStatus
from app.core.redis_keys import analysis_key
from app.intelligence.judge import materials
from app.intelligence.judge.inputs import (
    EntityRef,
    Team,
    TeamDocument,
    TeamSignals,
    build_judge_input,
)
from app.intelligence.judge.outline import outline
from app.intelligence.judge.split import judge_plan, plan_chunks
from app.intelligence.summary.llm import build_summary_input, summarize
from app.pipeline.entities.extract import extract_entities
from app.pipeline.models import ParsedDocument
from app.storage import get_storage
from app.worker.analysis_state import (
    TEAMS_FAILED,
    _candidates,
    failed_teams,
    fill_impact,
    new_document_rows,
    update_record,
)
from app.worker.celery_app import celery_app
from app.worker.judge_materials import material_signals
from app.worker.parsed_cache import SourceFile, get_prepared
from app.worker.past_decisions import past_signals
from app.worker.reference_signals import reference_signals
from app.worker.related_paragraphs import embed_changes, related_signals
from app.worker.runtime import get_sync_redis

logger = logging.getLogger(__name__)

# 판정 한 번(추론 medium)은 p95 ~20초, 가장 느린 새 문서가 ~38초(D 평가)라 여유를 둔다. 판정은 빠진 팀 재요청까지 최대 2번 → 작업 시간 제한(9분) 안
DEFAULT_TIMEOUT_SECONDS = 120.0
LLM_RETRIES = 2
REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
# reasoning 인자를 받는 모델 (그 밖의 모델에 보내면 400). 여기 없으면 추론 정도가 빠지고 모델 기본값으로 돈다.
# 받는 값은 모델마다 다르다: gpt-5.1 이후·gpt-6은 none|low|medium|high (minimal 없음). 모델을 바꾸면 다시 잰다
REASONING_MODEL = re.compile(r"^(gpt-5|gpt-6|o\d)")
# 판정 모듈은 '중간', API·화면은 '보통'
CONFIDENCE_TO_API = {"높음": "높음", "중간": "보통", "낮음": "낮음"}
# 판정 실패 종류 (impact.teamsError). not_configured는 다시 시도해도 같으므로 화면이 다시 시도 버튼을 숨긴다
TEAMS_NOT_CONFIGURED = "not_configured"
NO_CHANGE_REASON = "바뀐 내용이 없어 영향이 없습니다."
MINOR_REASON = "경미한 변경(공백·문장 부호·받침 오타)이라 판정하지 않았습니다."
# APITimeoutError는 APIConnectionError의 하위라, 작업에서 먼저 잡아 다시 시도하지 않는다
TRANSIENT_ERRORS = (openai.APIConnectionError, openai.RateLimitError, openai.InternalServerError)


@lru_cache(maxsize=1)
def get_llm_client() -> openai.OpenAI | None:
    if not settings.OPENAI_API_KEY:
        return None
    timeout = float(settings.LLM_TIMEOUT_SECONDS or DEFAULT_TIMEOUT_SECONDS)
    # 다시 시도는 Celery가 한다 (SDK 기본 재시도는 끈다)
    return openai.OpenAI(api_key=settings.OPENAI_API_KEY, timeout=timeout, max_retries=0)


def llm_setting(name: str) -> str:
    """.env의 LLM 설정값. 비어 있으면(.env.example처럼 'LLM_FLAGSHIP_MODEL='만 있어도) core/config.py의 기본값."""
    value = (getattr(settings, name) or "").strip()
    return value or Settings.model_fields[name].default


def model_name(configured: str = "", setting: str = "LLM_FLAGSHIP_MODEL") -> str:
    """쓸 모델 이름: configured(평가 스크립트의 --model 등) → .env → config.py 기본값 순서.
    API 키처럼 보이면(sk-로 시작) 기본 모델을 쓴다. 키를 모델 자리에 잘못 넣으면 그 값이 요청·오류 문구·로그에
    그대로 찍히므로 여기서 막는다 (값은 로그에 남기지 않는다)."""
    value = (configured or "").strip() or llm_setting(setting)
    if value.startswith("sk-"):
        default = Settings.model_fields[setting].default
        logger.error("%s에 API 키로 보이는 값이 있어 기본 모델(%s)을 씁니다. .env를 확인하세요.", setting, default)
        return default
    return value


def reasoning_effort(setting: str) -> str:
    """추론 정도 설정. 모르는 값(오타)이면 OpenAI가 400을 내 판정이 대체 결과가 되므로 기본값으로 바꾸고 로그를 남긴다."""
    value = llm_setting(setting).lower()
    if value not in REASONING_EFFORTS:
        default = Settings.model_fields[setting].default
        logger.error("%s 값(%s)을 알 수 없어 %s를 씁니다.", setting, value, default)
        return default
    return value


def with_reasoning(client: openai.OpenAI, model: str, effort: str):
    """client.responses.parse(...)에 reasoning={"effort": effort}를 붙인 클라이언트. 추론 모델이 아니면 그대로.
    판정·요약 모듈은 client.responses.parse만 부르므로 그 자리만 바꾼다."""
    if not REASONING_MODEL.match(model):
        return client
    return SimpleNamespace(responses=SimpleNamespace(parse=partial(client.responses.parse, reasoning={"effort": effort})))


def entity_refs(doc: ParsedDocument) -> tuple[EntityRef, ...]:
    """팀 문서 속 산출물 ID와 자리 (같은 ID·같은 자리는 한 번만)."""
    refs = {(e.id, e.location): EntityRef(e.id, e.location) for e in extract_entities(doc)}
    return tuple(refs.values())


def _load_team_documents(info: dict) -> list[tuple[dict, ParsedDocument]]:
    """팀 소유 HEAD 문서 (impact_input.team_documents 항목, 파싱 결과). 파싱 캐시를 쓰고, 없으면 파싱해서 캐시에 남긴다.
    읽지 못한 문서는 빼고 계속한다."""
    storage = get_storage()
    loaded = []
    for item in info.get("team_documents", []):
        try:
            prepared = get_prepared(
                storage, SourceFile(item["storage_key"], item.get("file_hash")),
                submitted=False, redis=get_sync_redis(), label=item["name"],
            )
        except Exception:
            logger.warning("판정용 팀 문서를 읽지 못해 뺍니다: %s", item.get("storage_key"), exc_info=True)
            continue
        loaded.append((item, prepared.document))
    return loaded


def _team_documents(
    info: dict, loaded: list[tuple[dict, ParsedDocument]] | None = None,
) -> dict[int, list[TeamDocument]]:
    """팀별 HEAD 문서 (목차·공유 ID). loaded가 없으면 직접 읽는다."""
    by_team: dict[int, list[TeamDocument]] = {}
    for item, doc in _load_team_documents(info) if loaded is None else loaded:
        by_team.setdefault(item["team_id"], []).append(TeamDocument(
            name=item["name"],
            outline=outline(doc),
            entities=entity_refs(doc),
            team_private=bool(item.get("team_private")),
        ))
    return by_team


def merge_signals(
    signals: dict[int, TeamSignals], paths: dict[int, tuple[str, ...]],
) -> dict[int, TeamSignals]:
    """관련 문단(재료 6)에 참조 경로(재료 5)를 더한다. 한쪽만 있는 팀도 넣는다."""
    return add_signal_fields(signals, {team_id: {"reference_path": path} for team_id, path in paths.items()})


def add_signal_fields(signals: dict[int, TeamSignals], fields: dict[int, dict]) -> dict[int, TeamSignals]:
    """팀 ID → TeamSignals 필드 값을 더한다 (참조 경로, 5단계 새 재료). 한쪽에만 있는 팀도 넣는다."""
    merged = dict(signals)
    for team_id, values in fields.items():
        merged[team_id] = replace(merged.get(team_id, TeamSignals()), **values)
    return merged


def merge_past(signals: dict[int, TeamSignals], past: dict[int, TeamSignals]) -> dict[int, TeamSignals]:
    """과거 기록(재료 7)을 더한다."""
    merged = dict(signals)
    for team_id, team_past in past.items():
        merged[team_id] = replace(merged.get(team_id, TeamSignals()), past_decisions=team_past.past_decisions)
    return merged


def _rows(record: dict) -> list[dict]:
    """판정·요약에 넣을 변경 행. 새 문서(HEAD 없음)는 내용 전체를 '추가'로 본다.
    새 문서 행은 분석 작업이 기록에 넣어 둔 것(new_document_rows)을 쓴다. 없으면(배포 전 기록, 미리 만들기 실패)
    파싱 캐시를 읽어 여기서 만든다."""
    stored = stored_change_rows(record)
    if stored is not None:
        return stored
    new = get_prepared(get_storage(), SourceFile(record["file_path"], record.get("file_hash")), submitted=True, redis=get_sync_redis())
    return new_document_rows(new.document)


def _judge(
    info: dict, rows: list[dict], client: openai.OpenAI, signals: dict[int, TeamSignals] | None = None,
    loaded: list[tuple[dict, ParsedDocument]] | None = None, enabled: materials.Materials = materials.OFF,
) -> tuple[list[dict], dict]:
    """signals: 팀 ID → 재료 5~7 (참조 경로·관련 문단). 없으면 목차·공유 ID로만 판정한다.
    loaded: 이미 읽은 팀 문서 (_load_team_documents). 없으면 여기서 읽는다.
    enabled: 5단계 새 재료 중 켠 것. 문제지 칸과 프롬프트 문장을 같은 값으로 맞춘다."""
    documents = _team_documents(info, loaded)
    teams = {
        team["team_id"]: Team(
            team_id=team["team_id"],
            name=team["name"],
            description=team.get("description") or "",
            keywords=tuple(team.get("keywords") or ()),
            documents=tuple(documents.get(team["team_id"], ())),
            # ponytail: DB(project_team)에 판정 제외 칸이 아직 없어 늘 False. DB 담당이 칸을 추가하면 그 값이 들어온다
            judge_excluded=bool(team.get("judge_excluded")),
        )
        for team in info.get("teams", [])
    }
    owner = teams.get(info.get("owner_team_id"))

    def build(part: list[dict]) -> dict:
        return build_judge_input(
            document_name=info.get("document_name", ""),
            owner_team=owner,
            rows=part,
            teams=teams.values(),
            document_team_private=bool(info.get("document_team_private")),
            signals=signals,
            materials=enabled,
        )

    model = model_name()
    effort = reasoning_effort("LLM_JUDGE_REASONING_EFFORT")
    # 문제지가 상한(32k 토큰, judge/split.CHUNK_TOKENS)을 넘으면 나눠서 동시에 판정하고 합친다. 수정본은 거의 1조각 = judge() 한 번 (judge/split.py)
    result = judge_plan(plan_chunks(rows, build), client=with_reasoning(client, model, effort), model=model,
                        materials=enabled)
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
        "chunks": result.chunks,                                   # 나눈 조각 수
        "unseen_changes": result.unseen_changes,                   # 못 본 행 (조각 수 초과·조각 실패·칸 잘림)
        "truncated_team_ids": list(result.truncated_team_ids),     # 그 때문에 '영향 있음·낮음'으로 바꾼 팀
        "change_locations": {str(no): loc for no, loc in result.change_locations.items()},   # 근거 번호 → 행 위치
        # 팀별 AI 판정 원본. 승인 요청 때 version_team_impact의 ai_* 칸이 된다 (documents/service._record_team_impacts)
        "judged_at": datetime.now(UTC).isoformat(),
        "teams": [
            {
                "team_id": item.team_id,
                "affected": item.affected,
                "confidence": CONFIDENCE_TO_API[item.confidence],
                "reason": item.reason,
                "evidence": item.evidence.model_dump(),
                "source": (
                    "fallback" if item.team_id in result.fallback_team_ids
                    else "truncated" if item.team_id in result.truncated_team_ids
                    else "llm"
                ),
            }
            for item in result.output.teams
        ],
    }
    return impact_teams, log


def _summarize(info: dict, rows: list[dict], is_new: bool, client: openai.OpenAI) -> tuple[list[str], dict]:
    problem = build_summary_input(document_name=info.get("document_name", ""), is_new=is_new, rows=rows)
    model = model_name(setting="LLM_SUMMARY_MODEL")
    effort = reasoning_effort("LLM_SUMMARY_REASONING_EFFORT")
    result = summarize(problem, client=with_reasoning(client, model, effort), model=model)
    log = {
        "model": result.model,
        "prompt_version": result.prompt_version,
        "latency_ms": result.latency_ms,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
    }
    return result.lines, log


# impact 안에서 작업마다 채우는 칸
SUMMARY_PART = {"ready": "summaryReady", "value": "summary", "log": "summary"}
TEAMS_PART = {"ready": "teamsReady", "value": "impactTeams", "log": "judge"}


def _store(analysis_id: int, part: dict, value, log: dict, teams_error: str | None = None,
           *, generation: int, token: str) -> bool:
    """현재 실행이 가진 칸만 채운다. 이전 시도 응답은 버린다."""
    name = part["log"]

    def change(record):
        running = record.get("impact_running", {}).get(name, {})
        if ("approval_request" in record or impact_ready(record, name)
                or impact_generation(record, name) != generation or running.get("token") != token):
            return None
        impact = record.get("impact") or {}
        if part is TEAMS_PART:
            record["impact"] = fill_impact(impact, teams=value, teams_error=teams_error)
        else:
            record["impact"] = fill_impact(impact, summary=value)
        record["impact_log"] = {**(record.get("impact_log") or {}), **log}
        record["impact_running"].pop(name)
        return record

    return update_record(get_sync_redis(), analysis_key(analysis_id), change) is not None


def _execute_impact(task, analysis_id: int, part: dict, generation: int, handler) -> str:
    redis = get_sync_redis()
    key = analysis_key(analysis_id)
    name = part["log"]
    token = uuid4().hex

    def claim(record):
        if (record.get("result", {}).get("status") != AnalysisStatus.COMPLETED
                or "approval_request" in record or impact_ready(record, name)
                or impact_generation(record, name) != generation
                or name in record.get("impact_running", {})):
            return None
        record.setdefault("impact_running", {})[name] = {"token": token, "started_at": time.time()}
        return record

    record = update_record(redis, key, claim)
    if record is None:
        return "SKIPPED" if redis.exists(key) else "MISSING"
    store = partial(_store, analysis_id, part, generation=generation, token=token)
    try:
        return handler(task, analysis_id, record, store)
    finally:
        def release(current):
            running = current.get("impact_running", {})
            if running.get(name, {}).get("token") != token:
                return None
            running.pop(name)
            return current

        update_record(redis, key, release)


def _changed_rows(record: dict, analysis_id: int) -> list[dict] | None:
    """변경 행. 만들지 못하면 None — 빈 목록([], 정말 바뀐 게 없음)과 구분해야
    판정이 '변경 없음 → 모든 팀 영향 없음'으로 새지 않는다."""
    try:
        return _rows(record)
    except Exception:
        logger.exception("판정·요약용 변경 행을 만들지 못했습니다: analysis_id=%s", analysis_id)
        return None


def minor_teams(info: dict) -> list[dict]:
    """경미한 변경: LLM 없이 모든 후보 팀을 영향 없음으로 둔다 (알림은 승인 요청 단계에서 보내지 않는다)."""
    return [
        {"name": team["name"], "checked": False, "confidence": "높음", "reason": MINOR_REASON}
        for team in _candidates(info)
    ]


def unchanged_teams(info: dict) -> list[dict]:
    """바뀐 내용이 없을 때: LLM을 부르지 않고 모든 후보 팀을 영향 없음으로 둔다 (제출자가 직접 추가할 수 있게 목록은 남긴다)."""
    return [
        {"name": team["name"], "checked": False, "confidence": "높음", "reason": NO_CHANGE_REASON}
        for team in _candidates(info)
    ]


@celery_app.task(bind=True, name=SUMMARY_TASK)
def summarize_impact(self, analysis_id: int) -> str:
    """3줄 요약을 채운다."""
    return _execute_impact(self, analysis_id, SUMMARY_PART, 0, _summarize_impact)


def _summarize_impact(self, analysis_id: int, record: dict, store) -> str:
    if is_minor(record):
        return "COMPLETED" if store([], {"summary": {"calls": 0, "skipped": "minor"}}) else "SKIPPED"
    client = get_llm_client()
    log: dict = {}
    if client is None:
        logger.warning("OPENAI_API_KEY가 없어 요약을 건너뜁니다: analysis_id=%s", analysis_id)
        summary, log["summary_error"] = [], "no_api_key"
    else:
        info = record.get("impact_input") or {}
        try:
            rows = _changed_rows(record, analysis_id)
            if rows is None:
                summary, log["summary_error"] = [], "rows_failed"
            else:
                summary, log["summary"] = _summarize(info, rows, not record.get("head"), client)
        except openai.APITimeoutError as exc:
            logger.warning("요약 응답 시간 초과: analysis_id=%s", analysis_id)
            summary, log["summary_error"] = [], type(exc).__name__
        except TRANSIENT_ERRORS as exc:
            if self.request.retries < LLM_RETRIES:
                raise self.retry(exc=exc, countdown=5 * (self.request.retries + 1)) from exc
            logger.exception("요약 실패: analysis_id=%s", analysis_id)
            summary, log["summary_error"] = [], type(exc).__name__
        except Exception as exc:  # SoftTimeLimitExceeded 포함
            logger.exception("요약 실패: analysis_id=%s", analysis_id)
            summary, log["summary_error"] = [], type(exc).__name__
    return "COMPLETED" if store(summary, log) else "SKIPPED"


@celery_app.task(bind=True, name=IMPACT_TASK)
def judge_impact(self, analysis_id: int, generation: int = 0) -> str:
    """영향 팀 판정을 채운다. 재시도 세대가 다르면 이전 작업을 건너뛴다."""
    return _execute_impact(self, analysis_id, TEAMS_PART, generation, _judge_impact)


def _judge_impact(self, analysis_id: int, record: dict, store) -> str:
    info = record.get("impact_input") or {}
    if is_minor(record):
        teams = minor_teams(info)
        return "COMPLETED" if store(teams, {"judge": {"calls": 0, "skipped": "minor"}}) else "SKIPPED"
    if not _candidates(info):
        # 알릴 팀이 없으면(팀 내부 문서, 다른 팀 없음, 모두 판정 제외) 변경 행·팀 문서 파싱·LLM 없이 끝낸다
        teams_log = {"judge": {"calls": 0, "skipped": "no_candidates"}}
        return "COMPLETED" if store([], teams_log) else "SKIPPED"
    rows = _changed_rows(record, analysis_id)
    client = get_llm_client()
    log: dict = {}
    teams_error: str | None = TEAMS_FAILED  # 성공 경로에서 None으로 바꾼다
    if rows is None:
        # 변경 행을 못 만들면 '변경 없음'이 아니다 → 실패로 두고 제출자가 고른다
        impact_teams, log["judge_error"] = failed_teams(info), "rows_failed"
    elif not rows:
        impact_teams, log["judge"] = unchanged_teams(info), {"calls": 0, "skipped": "no_changes"}
        teams_error = None
    elif client is None:
        logger.warning("OPENAI_API_KEY가 없어 판정을 건너뜁니다: analysis_id=%s", analysis_id)
        impact_teams, log["judge_error"] = failed_teams(info), "no_api_key"
        teams_error = TEAMS_NOT_CONFIGURED
    else:
        private = info.get("document_team_private")
        # 바뀐 행 임베딩은 재료 6(관련 문단)과 7(과거 기록 유사도)이 같이 쓴다. 실패하면 둘 다 빈 값으로 판정을 계속한다
        embedded = None
        if not private:
            try:
                embedded = embed_changes(rows)
            except Exception as exc:
                logger.warning("바뀐 행 임베딩 실패, 관련 문단·과거 기록 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
                log["embedding_error"] = type(exc).__name__
        # 재료 6: 바뀐 행과 비슷한 팀 문서 문단
        signals, log["related"] = (
            ({}, {"skipped": "team_private"}) if private
            else ({}, {"skipped": "no_embedding"}) if embedded is None
            else related_signals(record, rows, embedded)
        )
        # 재료 7: 비슷한 변경에서 사람이 AI 제안을 고친 기록 (팀마다 그 팀 기록에서). 수정 3을 켜면 확정 결과 전부
        past, log["past"] = (
            ({}, {"skipped": "team_private"}) if private
            else past_signals(record, {team["team_id"] for team in _candidates(info)}, embedded,
                              rows, materials.ENABLED.past_outcomes)
        )
        signals = merge_past(signals, past)
        try:
            loaded = _load_team_documents(info)
            # 재료 5: 참조 경로. 팀 내부 문서가 바뀌면 다른 팀 판정에 그 문서 이야기를 넣지 않는다 (재료 6과 같은 규칙)
            paths, log["references"] = (
                ({}, {"skipped": "team_private"}) if info.get("document_team_private")
                else reference_signals(record, info, loaded)
            )
            signals = merge_signals(signals, paths)
            # 5단계 새 재료: 켠 것만 (기본값 모두 꺼짐 → 아무것도 하지 않는다). 한 작업 안에서는 같은 값을 쓴다
            enabled = materials.for_job(materials.ENABLED, bool(info.get("alert_history")))
            rows, extra, materials_log = material_signals(record, info, rows, loaded, enabled)
            if materials_log:
                log["materials"] = materials_log
            signals = add_signal_fields(signals, extra)
            impact_teams, log["judge"] = _judge(info, rows, client, signals, loaded, enabled)
            teams_error = None
        except openai.APITimeoutError as exc:
            logger.warning("영향 팀 판정 응답 시간 초과: analysis_id=%s", analysis_id)
            impact_teams, log["judge_error"] = failed_teams(info), type(exc).__name__
        except TRANSIENT_ERRORS as exc:
            if self.request.retries < LLM_RETRIES:
                raise self.retry(exc=exc, countdown=5 * (self.request.retries + 1)) from exc
            logger.exception("영향 팀 판정 실패: analysis_id=%s", analysis_id)
            impact_teams, log["judge_error"] = failed_teams(info), type(exc).__name__
        except Exception as exc:  # SoftTimeLimitExceeded 포함
            logger.exception("영향 팀 판정 실패: analysis_id=%s", analysis_id)
            impact_teams, log["judge_error"] = failed_teams(info), type(exc).__name__
    return "COMPLETED" if store(impact_teams, log, teams_error) else "SKIPPED"
