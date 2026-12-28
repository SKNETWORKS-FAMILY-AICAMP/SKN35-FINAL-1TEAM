"""영향 팀 판정·요약 작업 (app/worker/tasks/impact.py). LLM은 정해 둔 답을 돌려주는 가짜 클라이언트로 대신한다."""

import hashlib
import json
from types import SimpleNamespace

import fakeredis
import httpx
import openai
import pytest

from app.core.document_workflow import IMPACT_TASK, SUMMARY_TASK
from app.documents.schemas import DocumentImpactResult
from app.intelligence.judge.schemas import Evidence, JudgeOutput, TeamJudgment
from app.intelligence.summary.llm import (
    SummaryOutput,
    build_summary_input,
    clean_line,
    summarize,
)
from app.storage.local import LocalStorage
from app.worker import parsed_cache
from app.worker import reference_signals as reference_module
from app.worker.tasks import documents as doc_tasks
from app.worker.tasks import impact as tasks

COMPANY = "company_7"
HEAD = "요구사항\n====\n\n## SFR-012 무료배송\n\n무료배송 기준은 50,000원입니다.\n"
MINE = "요구사항\n====\n\n## SFR-012 무료배송\n\n무료배송 기준은 70,000원입니다.\n"
ORDER_DOC = "인터페이스정의서\n====\n\n## IF-008 주문 생성\n\n관련 요구사항: SFR-012 무료배송 금액 계산\n"


class FakeLLM:
    """client.responses.parse(...)를 흉내 낸다. 판정·요약 양식에 따라 정해 둔 답을 돌려준다."""

    def __init__(self, *, judge=None, summary=None, judge_error=None):
        self.judge_reply, self.summary_reply, self.judge_error = judge, summary, judge_error
        self.inputs: dict[str, dict] = {}
        self.reasoning: dict[str, dict | None] = {}
        self.calls: dict[str, int] = {}
        self.responses = self

    def parse(self, *, model, instructions, input, text_format, reasoning=None):
        name = text_format.__name__
        self.inputs[name] = json.loads(input)
        self.reasoning[name] = reasoning
        self.calls[name] = self.calls.get(name, 0) + 1
        if name == "JudgeOutput" and self.judge_error:
            raise self.judge_error
        reply = self.judge_reply if name == "JudgeOutput" else self.summary_reply
        return SimpleNamespace(output_parsed=reply, usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def judgment(team_id, affected, confidence="중간"):
    evidence = Evidence(change_nos=[1], shared_entities=[], reference_path=[])
    return TeamJudgment(team_id=team_id, evidence=evidence, reason=f"팀 {team_id} 이유",
                        affected=affected, confidence=confidence)


@pytest.fixture
def env(tmp_path, monkeypatch):
    storage = LocalStorage(tmp_path)
    redis = fakeredis.FakeRedis(decode_responses=True)
    for module in (doc_tasks, tasks, reference_module):
        monkeypatch.setattr(module, "get_storage", lambda: storage)
        monkeypatch.setattr(module, "get_sync_redis", lambda: redis)
    monkeypatch.setattr(doc_tasks.settings, "PII_MASK_KEY", "test-only-fixed-key")
    sent = []
    monkeypatch.setattr(doc_tasks.celery_app, "send_task", lambda name, args: sent.append((name, args)))
    # 관련 문단 검색(DB·임베딩 모델)은 tests/unit/test_related_paragraphs.py에서 따로 본다
    monkeypatch.setattr(tasks, "embed_changes", lambda rows: (["q"], [[1.0]], "r"))
    monkeypatch.setattr(tasks, "related_signals", lambda record, rows, embedded=None: ({}, {"skipped": "test"}))
    # 과거 기록(DB·임베딩)은 tests/unit/test_past_decisions.py에서 따로 본다
    monkeypatch.setattr(tasks, "past_signals", lambda record, team_ids, embedded, *_: ({}, {"skipped": "test"}))
    return SimpleNamespace(storage=storage, redis=redis, sent=sent, monkeypatch=monkeypatch)


def use_llm(env, client):
    env.monkeypatch.setattr(tasks, "get_llm_client", lambda: client)


def put(storage, key, text):
    path = storage.root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def analyzed(env, analysis_id, *, new=MINE, head=HEAD, team_private=False):
    """백엔드가 만든 기록 → 분석 작업까지 끝낸 상태."""
    new_key = f"{COMPANY}/temp/new{analysis_id}.md"
    record = {
        "company_id": 7, "user_id": 1,
        "file_path": new_key, "file_hash": put(env.storage, new_key, new),
        "result": {"version_id": analysis_id, "status": "PENDING", "placeholder": True},
        "impact": {"summary": [], "impactTeams": [], "placeholder": True},
        "head": None, "base": None,
        "impact_input": {
            "document_name": "요구사항정의서",
            "owner_team_id": 1,
            "document_team_private": team_private,
            "teams": [
                {"team_id": 1, "name": "기획", "description": "요구사항", "keywords": ["요구사항"]},
                {"team_id": 4, "name": "주문·결제", "description": "주문 API", "keywords": ["주문"]},
                {"team_id": 6, "name": "QA", "description": "테스트", "keywords": []},
            ],
            "team_documents": [{
                "team_id": 4, "name": "인터페이스정의서_주문결제",
                "storage_key": f"{COMPANY}/head/if.md",
                "file_hash": put(env.storage, f"{COMPANY}/head/if.md", ORDER_DOC),
                "team_private": False,
            }],
        },
    }
    if head is not None:
        head_key = f"{COMPANY}/head/req{analysis_id}.md"
        record["head"] = {"storage_key": head_key, "file_hash": put(env.storage, head_key, head), "label": "v1"}
    env.redis.set(doc_tasks.analysis_key(analysis_id), json.dumps(record), ex=3600)
    assert doc_tasks.analyze_version.apply(args=[analysis_id]).get() == "COMPLETED"
    return record


def impact_of(env, analysis_id):
    record = json.loads(env.redis.get(doc_tasks.analysis_key(analysis_id)))
    return DocumentImpactResult.model_validate(record["impact"]), record


def run(analysis_id):
    """분석 뒤 워커가 등록하는 두 작업을 같은 순서(요약 → 판정)로 돌린다. 판정 결과 상태를 돌려준다."""
    tasks.summarize_impact.apply(args=[analysis_id]).get()
    return tasks.judge_impact.apply(args=[analysis_id]).get()


def test_completed_analysis_queues_summary_then_judgment(env):
    analyzed(env, 1)
    assert env.sent == [(SUMMARY_TASK, [1]), (IMPACT_TASK, [1])]


def test_summary_shows_before_judgment_finishes(env):
    use_llm(env, FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                         summary=SummaryOutput(lines=["무료배송 기준 50,000원 → 70,000원"])))
    analyzed(env, 11)

    assert tasks.summarize_impact.apply(args=[11]).get() == "COMPLETED"
    impact, _ = impact_of(env, 11)
    assert impact.summaryReady and not impact.teamsReady and impact.placeholder  # 프론트는 판정만 계속 기다린다
    assert impact.summary == ["무료배송 기준 50,000원 → 70,000원"]

    assert tasks.judge_impact.apply(args=[11]).get() == "COMPLETED"
    impact, record = impact_of(env, 11)
    assert impact.summaryReady and impact.teamsReady and not impact.placeholder
    assert impact.summary == ["무료배송 기준 50,000원 → 70,000원"]  # 판정이 요약을 덮어쓰지 않는다
    # related: 관련 문단 검색 기록, references: 참조 경로 계산 기록
    assert set(record["impact_log"]) == {"summary", "related", "past", "references", "materials", "judge"}
    assert "error" not in record["impact_log"]["references"]
    assert tasks.summarize_impact.apply(args=[11]).get() == "SKIPPED"  # 다시 돌려도 그대로


def test_old_record_without_ready_flags_reads_as_done():
    impact = DocumentImpactResult.model_validate({"summary": ["a"], "impactTeams": [], "placeholder": False})
    assert impact.summaryReady and impact.teamsReady


def test_judgment_is_converted_to_api_format(env):
    client = FakeLLM(
        judge=JudgeOutput(teams=[judgment(4, True, "높음"), judgment(6, False, "중간")]),
        summary=SummaryOutput(lines=["무료배송 기준 50,000원 → 70,000원", "SFR-012 수정", "그 외 변경 없음", "넷째 줄"]),
    )
    use_llm(env, client)
    analyzed(env, 2)

    assert run(2) == "COMPLETED"
    impact, record = impact_of(env, 2)
    assert impact.placeholder is False
    assert [(t.name, t.checked, t.confidence) for t in impact.impactTeams] == [
        ("주문·결제", True, "높음"), ("QA", False, "보통"),  # '중간' → '보통', team_id → 이름
    ]
    assert len(impact.summary) == 3  # 넷째 줄은 자른다
    assert record["impact_log"]["judge"]["calls"] == 1
    # 승인 요청 때 version_team_impact에 넣을 팀별 원본 (team_id·근거·출처)
    detail = record["impact_log"]["judge"]["teams"]
    assert [(t["team_id"], t["affected"], t["confidence"], t["source"]) for t in detail] == [
        (4, True, "높음", "llm"), (6, False, "보통", "llm"),
    ]
    assert detail[0]["evidence"]["change_nos"] == [1]
    assert set(detail[0]["evidence"]) == {"change_nos", "shared_entities", "reference_path"}
    assert record["impact_log"]["judge"]["judged_at"]

    # 문제지: 소유 팀(기획)은 판정 대상이 아니고, 팀 문서 구조·공유 엔티티가 들어간다
    problem = client.inputs["JudgeOutput"]
    assert [t["team_id"] for t in problem["teams"]] == [4, 6]
    order = problem["teams"][0]
    assert order["documents"][0]["name"] == "인터페이스정의서_주문결제"
    assert "IF-008 주문 생성" in order["documents"][0]["outline"]
    assert [e["id"] for e in order["shared_entities"]] == ["SFR-012"]
    assert run(2) == "SKIPPED"  # 두 번 돌려도 결과가 같다


def test_new_document_uses_its_content_as_added_rows(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, True)]),
                     summary=SummaryOutput(lines=["무료배송 요구사항을 정의하는 문서"]))
    use_llm(env, client)
    analyzed(env, 3, head=None)

    assert run(3) == "COMPLETED"
    changes = client.inputs["JudgeOutput"]["changes"]
    assert changes and {c["type"] for c in changes} == {"추가"}
    assert client.inputs["SummaryOutput"]["document"]["is_new"] is True


def test_llm_failure_marks_judge_failed_with_unchecked_candidates(env):
    use_llm(env, FakeLLM(judge_error=ValueError("bad"), summary=SummaryOutput(lines=["요약"])))
    analyzed(env, 4)

    assert run(4) == "COMPLETED"
    impact, record = impact_of(env, 4)
    # AI 판정이 아니므로 '영향 있음'으로 채우지 않는다. 후보 팀은 제출자가 고르도록 체크 해제로 남긴다
    assert impact.teamsReady and impact.teamsError == "failed"
    assert [(t.name, t.checked, t.confidence, t.reason) for t in impact.impactTeams] == [
        ("주문·결제", False, None, ""), ("QA", False, None, ""),
    ]
    assert impact.summary == ["요약"]
    assert record["impact_log"]["judge_error"] == "ValueError"


def test_transient_llm_error_is_retried_then_falls_back(env):
    error = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    use_llm(env, FakeLLM(judge_error=error, summary=SummaryOutput(lines=["요약"])))
    analyzed(env, 5)

    # apply()에서는 retry가 같은 프로세스에서 바로 다시 실행된다 → 두 번 다시 시도한 뒤 대체 결과
    assert run(5) == "COMPLETED"
    impact, _ = impact_of(env, 5)
    assert impact.teamsError == "failed"
    assert impact.impactTeams and not any(t.checked for t in impact.impactTeams)


def test_llm_timeout_is_not_retried(env):
    error = openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    client = FakeLLM(judge_error=error, summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 15)

    # 같은 입력은 다시 보내도 또 넘긴다 → 한 번만 묻고 바로 대체 결과
    assert run(15) == "COMPLETED"
    assert client.calls["JudgeOutput"] == 1
    impact, record = impact_of(env, 15)
    assert impact.teamsError == "failed"
    assert not any(t.checked for t in impact.impactTeams)
    assert record["impact_log"]["judge_error"] == "APITimeoutError"


def test_reasoning_effort_is_low_for_judge_and_none_for_summary(env):
    client = FakeLLM(judge=JudgeOutput(teams=[]), summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    env.monkeypatch.setattr(tasks.settings, "LLM_FLAGSHIP_MODEL", "gpt-6.1-terra")
    env.monkeypatch.setattr(tasks.settings, "LLM_SUMMARY_MODEL", "gpt-6-luna")
    env.monkeypatch.setattr(tasks.settings, "LLM_JUDGE_REASONING_EFFORT", "")
    env.monkeypatch.setattr(tasks.settings, "LLM_SUMMARY_REASONING_EFFORT", "")
    analyzed(env, 16)

    assert run(16) == "COMPLETED"
    # gpt-6도 추론 모델이다 (빠지면 모델 기본값으로 돈다). 새 모델은 minimal을 받지 않는다
    assert client.reasoning == {"JudgeOutput": {"effort": "low"}, "SummaryOutput": {"effort": "none"}}


def test_non_reasoning_model_gets_no_reasoning_option():
    client = FakeLLM()
    assert tasks.with_reasoning(client, "gpt-4.1-mini", "low") is client


def test_without_api_key_judge_is_not_configured_and_summary_is_empty(env):
    use_llm(env, None)
    analyzed(env, 6)

    assert run(6) == "COMPLETED"
    impact, _ = impact_of(env, 6)
    assert impact.summary == []
    assert impact.teamsError == "not_configured"
    assert impact.impactTeams and not any(t.checked for t in impact.impactTeams)


def no_team_document_loading(env):
    def fail(info):
        raise AssertionError("후보 팀이 없으면 팀 문서를 읽지 않는다")

    env.monkeypatch.setattr(tasks, "_load_team_documents", fail)


def test_team_private_document_has_no_candidate_teams(env):
    client = FakeLLM(judge=JudgeOutput(teams=[]), summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 7, team_private=True)
    no_team_document_loading(env)

    assert run(7) == "COMPLETED"
    impact, record = impact_of(env, 7)
    assert impact.impactTeams == []
    assert "JudgeOutput" not in client.calls
    assert record["impact_log"]["judge"] == {"calls": 0, "skipped": "no_candidates"}


def test_all_other_teams_excluded_skips_parsing_and_llm(env):
    client = FakeLLM(judge=JudgeOutput(teams=[]), summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 17)
    key = doc_tasks.analysis_key(17)
    record = json.loads(env.redis.get(key))
    for team in record["impact_input"]["teams"]:
        if team["team_id"] != record["impact_input"]["owner_team_id"]:
            team["judge_excluded"] = True
    env.redis.set(key, json.dumps(record), ex=3600)
    no_team_document_loading(env)

    assert run(17) == "COMPLETED"
    impact, record = impact_of(env, 17)
    assert impact.impactTeams == []
    assert "JudgeOutput" not in client.calls
    # 판정 안의 예외는 fallback으로 삼켜지므로 로그로 '읽지 않고 건너뜀'을 확인한다
    assert record["impact_log"]["judge"] == {"calls": 0, "skipped": "no_candidates"}


def test_unreadable_team_document_is_skipped(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 8)
    (env.storage.root / f"{COMPANY}/head/if.md").unlink()
    for cached in env.storage.root.glob(f"{COMPANY}/parsed/*/*.json"):
        cached.unlink()

    assert run(8) == "COMPLETED"
    assert client.inputs["JudgeOutput"]["teams"][0]["documents"] == []


def test_failed_analysis_is_not_judged(env):
    use_llm(env, FakeLLM())
    env.redis.set(doc_tasks.analysis_key(9), json.dumps({
        "result": {"status": "FAILED"}, "impact": {"placeholder": True},
    }))
    assert run(9) == "SKIPPED"
    assert run(999) == "MISSING"


def test_summary_drops_cjk_full_stops():
    assert clean_line("변경 후: '70,000원 이상입니다.'。") == "변경 후: '70,000원 이상입니다.'"
    assert clean_line("기준 변경。 위치는 SFR-012 ｡ ") == "기준 변경. 위치는 SFR-012"
    assert clean_line("。") == ""  # 마침표뿐인 줄은 빼진다
    assert clean_line("무료배송 기준 50,000원 → 70,000원") == "무료배송 기준 50,000원 → 70,000원"


def test_summary_skips_llm_when_nothing_changed():
    problem = build_summary_input(document_name="문서", is_new=False, rows=[])
    assert summarize(problem, client=None, model="m").lines == []


def test_impact_task_goes_to_default_queue():
    route = tasks.celery_app.amqp.router.route({}, "impact.judge")
    assert route["queue"].name == "default"
    assert parsed_cache  # 같은 캐시를 쓴다 (import 확인)


def test_model_comes_from_env_and_falls_back_to_config_default(monkeypatch):
    monkeypatch.setattr(tasks.settings, "LLM_FLAGSHIP_MODEL", "")
    monkeypatch.setattr(tasks.settings, "LLM_SUMMARY_MODEL", " gpt-6-luna ")
    assert tasks.model_name() == "gpt-6.1-terra"  # .env가 비면 config.py 기본값
    assert tasks.model_name(setting="LLM_SUMMARY_MODEL") == "gpt-6-luna"
    assert tasks.model_name(" gpt-5.4-nano ") == "gpt-5.4-nano"  # 평가 스크립트 --model이 우선


def test_api_key_in_model_setting_is_not_used_as_model_name(monkeypatch):
    monkeypatch.setattr(tasks.settings, "LLM_FLAGSHIP_MODEL", "sk-proj-abc")
    assert tasks.model_name() == "gpt-6.1-terra"
    assert tasks.model_name("sk-proj-abc") == "gpt-6.1-terra"


def test_reasoning_effort_comes_from_env_and_rejects_typos(monkeypatch):
    monkeypatch.setattr(tasks.settings, "LLM_JUDGE_REASONING_EFFORT", "Medium")
    monkeypatch.setattr(tasks.settings, "LLM_SUMMARY_REASONING_EFFORT", "")
    assert tasks.reasoning_effort("LLM_JUDGE_REASONING_EFFORT") == "medium"
    assert tasks.reasoning_effort("LLM_SUMMARY_REASONING_EFFORT") == "none"  # 비면 기본값
    monkeypatch.setattr(tasks.settings, "LLM_JUDGE_REASONING_EFFORT", "lwo")
    assert tasks.reasoning_effort("LLM_JUDGE_REASONING_EFFORT") == "low"  # 오타면 기본값 (400으로 판정이 무너지지 않게)


def test_unchanged_document_skips_llm_and_marks_teams_unaffected(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, True)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 21, new=HEAD)  # HEAD와 내용이 같다 → 변경 0건

    assert run(21) == "COMPLETED"
    impact, record = impact_of(env, 21)
    assert "JudgeOutput" not in client.calls and "SummaryOutput" not in client.calls
    assert [(t.name, t.checked, t.confidence) for t in impact.impactTeams] == [
        ("주문·결제", False, "높음"), ("QA", False, "높음"),
    ]
    assert impact.impactTeams[0].reason == tasks.NO_CHANGE_REASON
    assert record["impact_log"]["judge"]["skipped"] == "no_changes"


def test_minor_change_skips_llm_and_marks_teams_unaffected(env):
    """경미한 변경(받침 오타·문장 부호)은 승인·알림 없이 반영되므로 요약·판정 LLM을 부르지 않는다."""
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, True)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 22, new=HEAD.replace("기준은", "기준은,"))

    assert run(22) == "COMPLETED"
    impact, record = impact_of(env, 22)
    assert record["result"]["minor"]["is_minor"] is True
    assert client.calls == {}
    assert impact.summary == [] and impact.summaryReady and impact.teamsReady and not impact.placeholder
    assert [(t.name, t.checked) for t in impact.impactTeams] == [("주문·결제", False), ("QA", False)]
    assert impact.impactTeams[0].reason == tasks.MINOR_REASON
    assert record["impact_log"]["judge"]["skipped"] == "minor"
    assert record["impact_log"]["summary"]["skipped"] == "minor"


def test_value_change_is_not_minor_and_calls_llm(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 23)  # 50,000원 → 70,000원

    run(23)
    _, record = impact_of(env, 23)
    assert record["result"]["minor"]["is_minor"] is False
    assert client.calls == {"SummaryOutput": 1, "JudgeOutput": 1}


def test_rows_failure_is_judge_failure_not_unaffected(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, False), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 22)

    def broken(record):
        raise RuntimeError("rows")

    env.monkeypatch.setattr(tasks, "_rows", broken)
    assert run(22) == "COMPLETED"
    impact, record = impact_of(env, 22)
    assert client.calls == {}  # 빈 변경으로 LLM에 묻지 않는다
    assert impact.teamsError == "failed"
    assert [(t.name, t.checked, t.confidence) for t in impact.impactTeams] == [
        ("주문·결제", False, None), ("QA", False, None),
    ]
    assert record["impact_log"]["judge_error"] == "rows_failed"
    assert record["impact_log"]["summary_error"] == "rows_failed"
    assert impact.summaryReady and impact.summary == []



def test_long_new_document_is_judged_whole_not_cut(env):
    # 새 문서는 비교할 HEAD가 없어 전체가 '추가'다. 앞쪽만 자르면 뒤에만 관련된 팀을 놓치므로 전체를 넘긴다
    # (상한을 넘으면 판정 쪽에서 나눈다: judge/split.py, test_judge_split.py)
    body = "\n\n".join(f"일반 문단 {i}번 설명입니다." for i in range(100))
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    analyzed(env, 23, head=None, new=f"요구사항\n====\n\n{body}\n")

    assert run(23) == "COMPLETED"
    assert len(client.inputs["JudgeOutput"]["changes"]) == 101   # 제목 1 + 문단 100
    _, record = impact_of(env, 23)
    assert (record["impact_log"]["judge"]["chunks"], record["impact_log"]["judge"]["unseen_changes"]) == (1, 0)


def spy_prepared(env):
    """impact 작업이 파싱 캐시에서 꺼낸 원본 키 목록 (꺼내는 일은 그대로 한다)."""
    keys = []
    original = tasks.get_prepared

    def spy(storage, source, **kwargs):
        keys.append(source.storage_key)
        return original(storage, source, **kwargs)

    env.monkeypatch.setattr(tasks, "get_prepared", spy)
    return keys


def test_analysis_stores_new_document_rows_once(env):
    # 새 문서 변경 행은 분석 작업이 한 번 만들어 기록에 넣고, 요약·판정은 제출 파일을 다시 읽지 않는다
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    record = analyzed(env, 24, head=None)
    _, stored = impact_of(env, 24)
    assert stored["new_document_rows"] and {r["유형"] for r in stored["new_document_rows"]} == {"추가"}

    keys = spy_prepared(env)
    assert run(24) == "COMPLETED"
    assert record["file_path"] not in keys  # 팀 문서만 읽었다
    assert len(client.inputs["SummaryOutput"]["changes"]) == len(stored["new_document_rows"])


def test_modified_document_does_not_store_new_document_rows(env):
    analyzed(env, 25)
    _, stored = impact_of(env, 25)
    assert "new_document_rows" not in stored


def test_record_without_stored_rows_still_builds_new_document_rows(env):
    # 배포 전에 만든 기록(new_document_rows 없음)도 예전처럼 직접 만든다
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["요약"]))
    use_llm(env, client)
    record = analyzed(env, 26, head=None)
    key = doc_tasks.analysis_key(26)
    saved = json.loads(env.redis.get(key))
    expected = saved.pop("new_document_rows")
    env.redis.set(key, json.dumps(saved), ex=3600)

    keys = spy_prepared(env)
    assert run(26) == "COMPLETED"
    assert record["file_path"] in keys
    assert len(client.inputs["JudgeOutput"]["changes"]) == len(expected)


def test_alert_history_turns_on_only_when_backend_sent_some(env):
    # 운영 = v_final + 개선 1·2·3: 알림 이력이 없으면 해시 8717c3fd(칸 없음), 있으면 새 해시(칸 + 이미 알린 행 ④ 문장)
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]))
    use_llm(env, client)
    analyzed(env, 41)
    assert run(41) == "COMPLETED"
    assert impact_of(env, 41)[1]["impact_log"]["judge"]["prompt_hash"] == "8717c3fd"
    assert all("alert_history" not in team for team in client.inputs["JudgeOutput"]["teams"])

    analyzed(env, 42)
    key = doc_tasks.analysis_key(42)
    record = json.loads(env.redis.get(key))
    record["impact_input"]["alert_history"] = [{   # analysis_service._impact_input이 만드는 모양 (JSON이라 팀 ID는 글자)
        "document": "정책서", "rows": [{"유형": "수정", "위치": "배송비", "항목": "무료 기준", "이전 값": "기준은 50,000원입니다.", "이후 값": "기준은 70,000원입니다."}],
        "days_ago": 3, "alerted": {"4": True, "6": False}, "owner_team_id": 1,
    }]
    env.redis.set(key, json.dumps(record), ex=3600)
    assert run(42) == "COMPLETED"
    _, record = impact_of(env, 42)
    assert record["impact_log"]["judge"]["prompt_hash"] == "b040a1d5"
    assert record["impact_log"]["materials"]["alert_history"] == 3   # 팀 1(소유)·4·6
    teams = {t["team_id"]: t for t in client.inputs["JudgeOutput"]["teams"]}
    assert teams[4]["alert_history"]["alerted_before"]["document"] == "정책서"
    assert teams[6]["alert_history"]["alerted_before"] is None
    assert isinstance(teams[4]["alert_history"]["already_alerted_rows"], list)   # 수정 1: 이미 알린 팀만 칸이 채워진다
    assert teams[6]["alert_history"]["already_alerted_rows"] is None


def test_related_paragraphs_reach_the_judge_problem(env):
    from app.intelligence.judge.inputs import RelatedParagraph, TeamSignals

    paragraph = RelatedParagraph("인터페이스정의서_주문결제", "IF-008 주문 생성", "배송비 계산 규칙", 0.61)
    env.monkeypatch.setattr(
        tasks, "related_signals",
        lambda record, rows, embedded=None: ({4: TeamSignals(related_paragraphs=(paragraph,))}, {"paragraphs": 1}),
    )
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True, "높음"), judgment(6, False)]))
    use_llm(env, client)
    analyzed(env, 21)

    assert run(21) == "COMPLETED"
    teams = {t["team_id"]: t for t in client.inputs["JudgeOutput"]["teams"]}
    assert teams[4]["related_paragraphs"] == [{
        "document": "인터페이스정의서_주문결제", "location": "IF-008 주문 생성", "text": "배송비 계산 규칙", "score": 0.61,
        "found_by": "",   # 운영 v_final은 키워드 섞기를 켜서 칸이 생긴다
    }]
    assert teams[6]["related_paragraphs"] == []
    assert impact_of(env, 21)[1]["impact_log"]["related"] == {"paragraphs": 1}


def test_past_decisions_reach_the_judge_problem_with_team_candidates(env):
    from app.intelligence.judge.inputs import PastDecision, TeamSignals

    decision = PastDecision("요구사항정의서", "4. 배송 > FR-012: 70,000원 이상", "추가", "제출자", 3)
    seen = {}

    def past(record, team_ids, embedded, *_):
        seen.update(team_ids=team_ids, embedded=embedded)
        return {4: TeamSignals(past_decisions=(decision,))}, {"picked": 1}

    env.monkeypatch.setattr(tasks, "past_signals", past)
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True, "높음"), judgment(6, False)]))
    use_llm(env, client)
    analyzed(env, 21)

    assert run(21) == "COMPLETED"
    teams = {t["team_id"]: t for t in client.inputs["JudgeOutput"]["teams"]}
    assert teams[4]["past_decisions"] == [{
        "document": "요구사항정의서", "change": "4. 배송 > FR-012: 70,000원 이상", "action": "추가", "actor": "제출자",
        "days_ago": 3, "same_document": True, "shared_ids": [],   # 수정 3 칸 (운영 ENABLED.past_outcomes)
    }]
    assert teams[6]["past_decisions"] == []
    # 판정 대상 팀(소유 팀 제외)만 넘기고, 관련 문단과 같은 임베딩을 쓴다
    assert seen["team_ids"] == {t["team_id"] for t in client.inputs["JudgeOutput"]["teams"]}
    assert seen["embedded"] == (["q"], [[1.0]], "r")
    assert impact_of(env, 21)[1]["impact_log"]["past"] == {"picked": 1}


def test_embedding_failure_judges_without_related_and_past(env):
    def broken(rows):
        raise RuntimeError("model down")

    env.monkeypatch.setattr(tasks, "embed_changes", broken)
    env.monkeypatch.setattr(tasks, "past_signals", lambda record, team_ids, embedded, *_: (
        ({}, {"skipped": "no_embedding"}) if embedded is None else ({}, {"unexpected": True})
    ))
    use_llm(env, FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)])))
    analyzed(env, 21)

    assert run(21) == "COMPLETED"
    log = impact_of(env, 21)[1]["impact_log"]
    assert (log["embedding_error"], log["related"], log["past"]) == (
        "RuntimeError", {"skipped": "no_embedding"}, {"skipped": "no_embedding"},
    )
    assert "judge_error" not in log


def test_stale_impact_attempt_cannot_overwrite_retry(env):
    analyzed(env, 301)
    key = doc_tasks.analysis_key(301)
    record = json.loads(env.redis.get(key))
    record["impact_retries"] = 1
    record["impact_running"] = {"judge": {"token": "new", "started_at": 1}}
    env.redis.set(key, json.dumps(record), keepttl=True)
    assert tasks.judge_impact.apply(args=[301]).get() == "SKIPPED"
    assert tasks.judge_impact.apply(args=[301, 1]).get() == "SKIPPED"
    assert not tasks._store(301, tasks.TEAMS_PART, [], {}, generation=0, token="old")
    assert not impact_of(env, 301)[0].teamsReady
    assert tasks._store(301, tasks.TEAMS_PART, [], {}, generation=1, token="new")
    assert impact_of(env, 301)[0].teamsReady


def test_formula_punctuation_change_runs_summary_and_impact(env):
    client = FakeLLM(judge=JudgeOutput(teams=[judgment(4, True), judgment(6, False)]),
                     summary=SummaryOutput(lines=["계산식 변경"]))
    use_llm(env, client)
    analyzed(env, 302, head="# 계산 규칙\n\n계산식 (1+2)*3\n", new="# 계산 규칙\n\n계산식 1+2*3\n")
    assert run(302) == "COMPLETED"
    _, record = impact_of(env, 302)
    assert not record["result"]["minor"]["is_minor"]
    assert client.calls == {"SummaryOutput": 1, "JudgeOutput": 1}
