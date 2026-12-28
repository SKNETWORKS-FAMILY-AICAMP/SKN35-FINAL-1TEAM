"""영향 팀 판정 입력 구성 (IMP-01)

LLM이 "이 변경 때문에 어느 팀이 산출물·코드를 고쳐야 하나"를 판정할 수 있도록
변경 내용과 팀 정보를 한 장의 문제지(dict → JSON)로 묶는다. 판정은 IMP-02가 한다.

입력 재료 7가지                          어디서 오나                        언제
1. 변경 문단 + 유형                      diff (analyze().rows)              MVP
2. 팀 설명·키워드                        project_team                       MVP
3. 팀 소유 문서 정보                     팀 소유 HEAD 문서의 이름·구조       MVP
4. 공유 엔티티 (+ 팀 문서 속 위치)       변경 ID ∩ 팀 문서 ID               MVP
5. 참조 거리·경로                        참조 관계 재귀 쿼리 (CHG-03)        2단계
6. 관련 문단 유사도                      pgvector 검색 (CHG-05)             2단계
7. 과거 팀 추가·제외 기록                제출자·승인권자의 수정 이력         데이터가 쌓인 뒤
5~7은 호출하는 쪽이 DB에서 구해 TeamSignals로 넘긴다. 아직 없으면 넘기지 않으면 된다.

5단계 새 재료 (judge/materials.py, 켜야 문제지에 칸이 생긴다. 꺼져 있으면 문제지가 v_base와 같다)
4-2ⓐ 유사 문단의 found_by (벡터·키워드·둘 다)        related_paragraphs[].found_by
4-3  앞뒤 문맥                                       changes[].context
4-4  다른 문서의 일정                                teams[].schedule_paragraphs
4-5  담당 팀                                         teams[].assigned_items
4-6  알림 이력                                       teams[].alert_history
4-7  문서 상하위 관계                                teams[].changed_document_follows

지키는 규칙
1. 후보를 미리 좁히지 않는다. 근거가 하나도 없는 팀도 넣는다 (재현율 보호, 기획서 6-3).
2. 소유 팀은 규칙상 항상 알림을 받으므로 판정 대상에서 빼고 document.owner_team 에만 적는다.
   팀이 없는 PM이 올린 문서는 소유 팀이 없다(None) → 모든 팀이 판정 대상.
   판정 제외 팀(Team.judge_excluded, PMO)도 뺀다. 팀 이름이 아니라 이 표시로 고른다 (규칙 7).
3. '팀 내부' 문서는 다른 팀 판정에 쓰지 않는다: 요약·공유 엔티티·참조 경로·관련 문단·과거 기록 모두.
   근거는 화면에 그대로 보이므로, 여기서 섞이면 내용이 새어 나간다.
4. 바뀐 문서 자체가 '팀 내부'면 알림은 소유 팀 안에서만 → 판정할 팀이 없다 (IMP-06).
5. 노이즈 문단은 빼고, 인젝션 의심 문단은 표시를 붙여 넘긴다.
6. 글은 마스킹된 것만 받는다. 이 함수는 마스킹하지 않는다 → 호출하는 쪽 책임.
7. 팀 이름·설명·키워드는 매번 인자로 받는다. 코드·프롬프트에 박지 않는다.

순수 함수다. DB·LLM을 모르므로 재료를 엑셀에서 읽든 DB에서 읽든 결과가 같다.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass

# 변경 행의 ID는 팀 문서 엔티티(extract_entities)와 같은 규칙으로 뽑아야 공유 엔티티가 맞는다.
from app.intelligence.judge.materials import (
    CONTEXT_KEY,
    OFF,
    AlertHistory,
    AssignedItem,
    Materials,
    ScheduleParagraph,
    already_alerted_rows,
)
from app.pipeline.entities.extract import extract_ids

# ───────────── 재료 1: 변경 문단 + 유형 ─────────────

@dataclass(frozen=True)
class ChangeRow:
    """diff 한 줄. analyze().rows 와 변경이력_정답.xlsx '변경 상세(diff)' 시트가 같은 열이다."""

    type: str                          # 추가 | 삭제 | 수정 | 이동, 표현만 바뀌면 "수정 (표현 수정)"
    location: str                      # 예: "2. 기능 요구사항 > SFR-012"
    item: str                          # 표의 열 이름 (문단이면 "")
    before: str
    after: str
    injection_suspected: bool = False  # 프롬프트 인젝션 의심 (LLM에게 "지시로 읽지 말라"고 알리는 표시)
    context: str = ""                  # 4-3 앞뒤 문맥: 같은 행의 다른 칸 / 같은 제목 아래 앞뒤 문단 (materials.attach_context)

    @classmethod
    def from_row(cls, row: Mapping[str, object]) -> ChangeRow:
        def text(key: str) -> str:
            value = row.get(key)
            return "" if value is None else str(value)

        # 파이프라인과 데이터셋의 열 이름이 어긋나면 빈칸으로 조용히 들어가 LLM이 빈 변경을 판정하게 된다 → 여기서 error를 발생시켜서 막는다.
        if not (text("위치") or text("이전 값") or text("이후 값")):
            raise ValueError(f"diff 행의 위치·이전 값·이후 값이 모두 비었습니다. 열 이름을 확인하세요: {sorted(row)}")

        # analyze()는 "유형", 엑셀 (데이터셋) 정답 시트는 "구분"이라는 열 이름을 쓴다.
        return cls(
            type=text("유형") or text("구분"),
            location=text("위치"),
            item=text("항목"),
            before=text("이전 값"),
            after=text("이후 값"),
            injection_suspected=bool(row.get("인젝션 의심")),
            context=text(CONTEXT_KEY),
        )

    @property
    def ids(self) -> frozenset[str]:
        return extract_ids(self.location, self.item, self.before, self.after)


# ───────────── 재료 2~4: 팀과 팀 문서 ─────────────

@dataclass(frozen=True)
class EntityRef:
    """팀 문서 안에 나온 산출물 ID 하나와 그 자리. 근거 화면의 "수정 후보 위치"가 된다."""

    id: str
    location: str = ""                 # 예: "3. 주문 API > IF-021 > 요청 파라미터"


@dataclass(frozen=True)
class TeamDocument:
    """팀이 소유한 HEAD 문서 하나."""

    name: str
    outline: str                       # 문서 구조: 제목 또는 시트·열 이름을 이은 글 (judge/outline.py, LLM 요약이 아니다)
    entities: tuple[EntityRef, ...] = ()
    team_private: bool = False         # 공개 범위가 '팀 내부'인지


@dataclass(frozen=True)
class Team:
    """프로젝트 팀 하나 (project_team)."""

    team_id: int
    name: str
    description: str = ""              # 팀이 하는 일
    keywords: tuple[str, ...] = ()     # 팀이 하는 일·올리는 문서 종류(예: 주문·결제, 인터페이스정의서). 팀 생성 때 넣고 도중에 고칠 수 있다
    documents: tuple[TeamDocument, ...] = ()
    judge_excluded: bool = False       # 판정 제외 팀 (PMO: 모든 변경의 업데이트 알림을 받아 판정할 필요가 없다)


# ───────────── 재료 5~7: 이번 변경에 대해 DB에서 구해 오는 것 ─────────────

@dataclass(frozen=True)
class RelatedParagraph:
    """바뀐 문단과 비슷한 팀 문서 문단 (CHG-05)."""

    document: str
    location: str
    text: str                          # 마스킹된 글
    score: float                       # 유사도 0~1
    found_by: str = ""                 # 4-2ⓐ 키워드 섞기를 켰을 때만: "벡터" | "키워드" | "둘 다" (어느 검색으로 들어왔나)


@dataclass(frozen=True)
class PastDecision:
    """과거 변경에서 사람이 이 팀에 대해 확정한 기록.

    v_final: 사람이 AI 판정을 고친 것만 ("추가" | "제외").
    수정 3(materials.past_outcomes): 확정 결과 전부. AI가 맞힌 것은 "있음-AI맞음" | "없음-AI맞음".
    """

    document: str                      # 그때 바뀐 문서
    change: str                        # 그때 바뀐 내용 한 줄 (마스킹된 글)
    action: str                        # PAST_ACTIONS 중 하나
    actor: str                         # "제출자" | "승인권자"
    days_ago: int                      # 기록이 생긴 지 며칠 지났나. LLM이 "최근 기록을 더 믿는" 근거
    ids: tuple[str, ...] = ()          # 수정 3: 그때 바뀐 행들에 나온 산출물 ID (같은 항목 기록을 찾는다)


ADDED, REMOVED, KEPT_AFFECTED, KEPT_UNAFFECTED = "추가", "제외", "있음-AI맞음", "없음-AI맞음"
PAST_ACTIONS = (ADDED, REMOVED, KEPT_AFFECTED, KEPT_UNAFFECTED)
PAST_IDS = 20   # 기록에 남기는 ID 수 상한


def past_action(ai_affected: bool, final_affected: bool) -> str:
    """AI 판정과 사람의 최종 결과 → 기록 값. 운영(DB)과 실험이 같은 함수를 쓴다."""
    if ai_affected == final_affected:
        return KEPT_AFFECTED if final_affected else KEPT_UNAFFECTED
    return ADDED if final_affected else REMOVED


def past_affected(action: str) -> bool:
    """기록 값 → 사람이 영향 있음으로 확정했는지."""
    return action in (ADDED, KEPT_AFFECTED)


# 수정 3: 유사도가 이보다 낮은 기록은 같은 문서·같은 ID가 아니면 넣지 않는다. 지금 기록 문장은 위치 글이 비슷하면
# 0.24~0.45여도 1순위로 붙었다 (D 기록 붙은 쌍 97.8%). 0.6은 D 사후 계산에서 쓴 값이다
# ponytail: 한 번 고른 값. 새 데이터에서 기록이 붙는 쌍 비율을 보고 조정한다
PAST_MIN_SIMILARITY = 0.6


def pick_past_decisions(
    candidates: Iterable[tuple[PastDecision, float]],
    *,
    k: int = 5,
    half_life_days: float = 30.0,
    min_similarity: float = 0.0,
    document: str = "",
    ids: frozenset[str] = frozenset(),
) -> tuple[PastDecision, ...]:
    """과거 기록 후보 중 프롬프트에 넣을 상위 k개를 고른다.

    candidates: (기록, 이번 변경과의 유사도 0~1) 쌍. 유사도는 호출하는 쪽이 구한다 (pgvector 등).
    점수 = 유사도 × 0.5^(경과일 / 반감기) → 비슷하면서 최근인 기록이 위로 온다.
    기록을 전부 넣으면 입력이 길어져 판정이 흐려지므로 k개로 자른다.
    수정 3 (document·ids를 주면): 같은 문서이면서 이번 변경과 같은 ID가 나오는 기록은 문턱과 상관없이 넣고 맨 위로 올린다.
    나머지는 min_similarity 이상만. 기본값(문턱 0, 문서·ID 없음)이면 v_final 고르기와 같다.
    """
    # ponytail: k·반감기는 고정 기본값. 실험(과거 기록 ablation)으로 조정한다.
    def same_item(decision: PastDecision) -> bool:
        return bool(document) and decision.document == document and not ids.isdisjoint(decision.ids)

    def score(item: tuple[PastDecision, float]) -> float:
        decision, similarity = item
        return (similarity + same_item(decision)) * 0.5 ** (decision.days_ago / half_life_days)

    kept = [item for item in candidates if item[1] >= min_similarity or same_item(item[0])]
    return tuple(decision for decision, _ in sorted(kept, key=score, reverse=True)[:k])


@dataclass(frozen=True)
class TeamSignals:
    """한 팀에 대한 재료 5~7. 없는 재료는 빈 값으로 둔다."""

    reference_path: tuple[str, ...] = ()   # 참조 경로: 바뀐 문서 → … → 팀 문서 (문서 이름). 비면 연결 없음
    related_paragraphs: tuple[RelatedParagraph, ...] = () # 관련 문단 유사도
    past_decisions: tuple[PastDecision, ...] = ()     # 과거 기록 : pick_past_decisions() 로 고른 상위 k개
    # 5단계 새 재료 (judge/materials.py). 재료를 켰을 때만 문제지에 들어간다
    schedule_paragraphs: tuple[ScheduleParagraph, ...] = ()  # 4-4 바뀐 날짜 근처 날짜가 적힌 이 팀 일정 (바뀐 문서의 이 팀 담당 행 + 이 팀 문서)
    assigned_items: tuple[AssignedItem, ...] = ()            # 4-5 바뀐 ID를 이 팀이 맡는다고 적은 표 행
    alert_history: AlertHistory | None = None               # 4-6 같은 결정으로 보이는 앞선 변경에서 이 팀이 받은 알림·직접 바꾼 변경
    changed_document_follows: tuple[str, ...] = ()           # 4-7 바뀐 문서가 참조하는(따르는) 이 팀 문서 이름
    shared_fields: Mapping[tuple[str, str], bool | None] | None = None  # 수정 2 (공유 ID, 팀 문서) → 바뀐 칸이 그 자리에 있나 (materials.shared_fields)


# ───────────── 문제지 만들기 (LLM 판정기(IMP-02)에 넘기는 입력 데이터 함수) ─────────────

def build_judge_input(
    *,
    document_name: str,
    owner_team: Team | None,
    rows: Iterable[Mapping[str, object]],
    teams: Iterable[Team],
    signals: Mapping[int, TeamSignals] | None = None,
    document_team_private: bool = False,
    materials: Materials = OFF,
) -> dict:
    """판정 입력을 만든다.

    document_name:         바뀐 문서 이름
    owner_team:            바뀐 문서의 소유 팀 (HEAD 버전의 project_team_id). 팀 없는 PM의 문서면 None
    rows:                  diff 결과 (analyze().rows 또는 정답 시트의 행). "노이즈"가 참인 행은 뺀다
    teams:                 프로젝트의 모든 팀 (소유 팀이 섞여 있어도 된다)
    signals:               team_id → 재료 5~7. 없으면 생략
    document_team_private: 바뀐 문서의 공개 범위가 '팀 내부'인지
    materials:             5단계 새 재료 중 켠 것. 켠 재료만 칸을 만든다 (기본값: 모두 꺼짐 = v_base 문제지)
    """
    rows = [row for row in rows if not row.get("노이즈")]
    changes = [ChangeRow.from_row(row) for row in rows]
    teams = list(teams)
    signals = signals or {}

    # 변경 번호(1부터)는 LLM이 근거에서 "몇 번 변경 때문"이라고 가리키는 데 쓴다.
    change_nos_by_id: dict[str, list[int]] = defaultdict(list)
    for no, change in enumerate(changes, start=1):
        for entity_id in sorted(change.ids):
            change_nos_by_id[entity_id].append(no)

    private_documents = {doc.name for team in teams for doc in team.documents if doc.team_private}
    owner_team_id = owner_team.team_id if owner_team else None

    judged_teams = [] if document_team_private else [
        _team_entry(team, change_nos_by_id, signals.get(team.team_id, TeamSignals()), private_documents, materials,
                    document_name, rows)
        for team in teams
        if team.team_id != owner_team_id and not team.judge_excluded
    ]

    return {
        "document": {"name": document_name, "owner_team": owner_team.name if owner_team else None},
        "changes": [_change_entry(no, change, materials) for no, change in enumerate(changes, start=1)],
        "teams": judged_teams,
    }


def _change_entry(no: int, change: ChangeRow, materials: Materials) -> dict:
    entry = {
        "no": no,
        "type": change.type,
        "location": change.location,
        "item": change.item,
        "before": change.before,
        "after": change.after,
        "ids": sorted(change.ids),
        "injection_suspected": change.injection_suspected,
    }
    if materials.context:
        entry["context"] = change.context
    return entry


def _team_entry(
    team: Team,
    change_nos_by_id: Mapping[str, list[int]],
    signals: TeamSignals,
    private_documents: set[str],
    materials: Materials,
    document_name: str = "",
    rows: list[Mapping[str, object]] | None = None,
) -> dict:
    documents = [doc for doc in team.documents if not doc.team_private]
    # 참조 경로는 중간에 팀 내부 문서를 하나라도 지나면 통째로 뺀다 (경로 자체가 그 문서의 존재를 드러낸다).
    path = () if private_documents.intersection(signals.reference_path) else signals.reference_path

    entry = {
        "team_id": team.team_id,
        "name": team.name,
        "description": team.description,
        "keywords": list(team.keywords),
        "documents": [{"name": doc.name, "outline": doc.outline} for doc in documents],
        "shared_entities": [
            {"id": entity.id, "change_nos": change_nos_by_id[entity.id], "document": doc.name, "location": entity.location}
            for doc in documents
            for entity in doc.entities
            if entity.id in change_nos_by_id
        ],
        "reference_path": list(path),
        "reference_distance": len(path) - 1 if path else None,
        "related_paragraphs": [
            _paragraph_entry(paragraph, materials)
            for paragraph in signals.related_paragraphs if paragraph.document not in private_documents
        ],
        "past_decisions": [
            _past_entry(decision, document_name, change_nos_by_id, materials)
            for decision in signals.past_decisions if decision.document not in private_documents
        ],
    }
    # 5단계 새 재료: 켠 재료만 칸을 만든다. 팀 내부 문서에서 온 것은 다른 재료와 같이 뺀다 (규칙 3)
    if materials.shared_fields:   # 수정 2: 공유 ID마다 바뀐 칸이 이 팀 문서의 그 자리에도 있는지 (못 찾으면 null)
        found = signals.shared_fields or {}
        for entity in entry["shared_entities"]:
            entity["changed_in_team_doc"] = found.get((entity["id"], entity["document"]))
    if materials.schedule:
        entry["schedule_paragraphs"] = [
            asdict(item) for item in signals.schedule_paragraphs if item.document not in private_documents
        ]
    if materials.assignment:
        entry["assigned_items"] = [
            asdict(item) for item in signals.assigned_items if item.document not in private_documents
        ]
    if materials.alert_history:
        history = signals.alert_history

        def shown(record):
            return asdict(record) if record is not None and record.document not in private_documents else None

        entry["alert_history"] = None if history is None else {
            "same_decision": list(history.same_decision),
            "alerted_before": shown(history.alerted_before),
            "changed_own_document": shown(history.changed_own_document),
            "recent": [asdict(item) for item in history.recent if item.document not in private_documents],
        }
        if history is not None and materials.alert_new_values:   # 수정 1: 이 문제지(조각)의 행 번호로 센다
            entry["alert_history"]["already_alerted_rows"] = (
                None if history.known_words is None else already_alerted_rows(rows or [], history.known_words))
    if materials.hierarchy:
        entry["changed_document_follows"] = [
            name for name in signals.changed_document_follows if name not in private_documents
        ]
    return entry


def _past_entry(decision: PastDecision, document_name: str, change_nos_by_id: Mapping[str, list[int]],
                materials: Materials) -> dict:
    """과거 기록 한 개. 수정 3을 켜면 ID 목록 대신 이번 변경과 같은 문서인지·같이 나오는 ID를 넣는다 (꺼지면 v_final 모양)."""
    entry = asdict(decision)
    ids = entry.pop("ids")
    if materials.past_outcomes:
        entry["same_document"] = decision.document == document_name
        entry["shared_ids"] = sorted(set(ids) & change_nos_by_id.keys())
    return entry


def _paragraph_entry(paragraph: RelatedParagraph, materials: Materials) -> dict:
    """유사 문단 한 개. found_by(어느 검색으로 들어왔나)는 4-2ⓐ 키워드 섞기를 켰을 때만 넣는다."""
    entry = asdict(paragraph)
    if not materials.keyword:
        del entry["found_by"]
    return entry
