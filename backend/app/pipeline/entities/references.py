"""문서 간 참조 관계 (CHG-03) → 영향 팀 판정 재료 5: 참조 경로·거리.

참조 관계 만드는 규칙
    문서 A가 '참조(mention)'한 ID를 문서 B가 '정의(define)'하면 A → B ("A는 B를 참조한다").
    정의·참조 구분은 extract_entities가 이미 한다 (제목·표 행 키 = 정의, 그 밖 = 참조).
    예) 테스트케이스가 SFR-012를 언급하고 요구사항정의서가 SFR-012를 정의 → 테스트케이스 → 요구사항정의서

참조 경로 (judge/inputs.TeamSignals.reference_path)
    바뀐 문서를 '참조하는 쪽'으로 거슬러 올라가며 찾는다. 바뀐 문서에 기대는 문서가 고쳐질 가능성이 크기 때문이다.
        거리 1: 팀 문서가 바뀐 문서를 바로 참조                바뀐 문서 ← 팀 문서
        거리 2: 바뀐 문서를 참조하는 문서를 팀 문서가 참조     바뀐 문서 ← 중간 문서 ← 팀 문서
    경로는 (바뀐 문서, …, 팀 문서) 순서의 문서 이름 튜플이다. 찾지 못하면 결과에 없다 (= 연결 없음).

    바뀐 문서의 엔티티는 기준(HEAD) 버전과 제출본을 합쳐 넘긴다. 판정은 승인 전에 '이번 변경으로' 영향받는 팀을 찾는 일이다.
        제출본에만 있는 ID: 이번 변경으로 새로 생기는 연결
        HEAD에만 있는 ID:  이번 변경으로 끊기는 연결 (지운 항목을 참조하던 팀이 꼭 알아야 한다)
    다른 문서는 HEAD만 쓴다. 승인 전인 남의 수정본을 근거로 알림을 보내지 않는다.

순수 함수다. DB를 모르므로 실험(파일에서 파싱한 엔티티)과 운영(판정 워커가 파싱 캐시에서 뽑은 엔티티)이 같은 함수를 쓴다.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterable, Mapping

from app.pipeline.models import Entity

ReferenceGraph = dict[str, set[str]]   # 문서 이름 → 이 문서를 참조하는 문서 이름들 (거꾸로 된 방향)


def build_reference_graph(entities_by_document: Mapping[str, Iterable[Entity]]) -> ReferenceGraph:
    """문서별 엔티티 → "누가 나를 참조하나" 그래프.

    - 한 ID를 여러 문서가 정의하면(복사·중복 정의) 그 문서들 모두와 잇는다.
    - 아무도 정의하지 않은 ID(외부 문서의 ID 등)는 잇지 않는다.
    - 자기 자신을 참조하는 것(같은 문서 안의 정의·참조)은 뺀다.
    """
    defined_in: dict[str, set[str]] = defaultdict(set)   # ID → 정의한 문서들
    mentioned_in: dict[str, set[str]] = defaultdict(set)  # ID → 참조한 문서들
    for document, entities in entities_by_document.items():
        for entity in entities:
            target = defined_in if entity.role == "define" else mentioned_in
            target[entity.id].add(document)

    referenced_by: ReferenceGraph = defaultdict(set)
    for entity_id, definers in defined_in.items():
        for definer in definers:
            referenced_by[definer] |= mentioned_in.get(entity_id, set()) - {definer}
    return dict(referenced_by)


def reference_paths(
    graph: ReferenceGraph,
    changed_document: str,
    *,
    skip: Collection[str] = (),
    no_transit: Collection[str] = (),
    max_distance: int | None = None,
) -> dict[str, tuple[str, ...]]:
    """바뀐 문서에서 거슬러 닿는 문서마다 가장 짧은 참조 경로 (바뀐 문서, …, 그 문서).

    skip:         지나가지도, 도착하지도 않을 문서. '팀 내부' 문서를 넣는다.
                  경로에 이름이 보이면 그 문서의 존재가 새기 때문이다 (judge/inputs 규칙 3).
                  build_judge_input도 팀 내부 문서를 지나는 경로를 지우지만, 여기서 미리 피해야
                  공개 문서만으로 돌아가는 다른 경로가 있을 때 그 경로를 찾는다.
    no_transit:   도착은 하지만 중간 경유지로는 쓰지 않을 문서 (허브 문서, hub_documents).
                  ID를 두루 언급하는 문서를 거치면 거의 모든 문서가 거리 2가 된다.
    max_distance: 이보다 먼 문서는 찾지 않는다. None이면 끝까지 (문서 수십 개라 비용 걱정 없음).
    """
    # 너비 우선 탐색(BFS): 가까운 문서부터 차례로 넓혀 가므로, 처음 닿은 경로가 곧 가장 짧은 경로다.
    paths: dict[str, tuple[str, ...]] = {changed_document: (changed_document,)}
    queue = deque([changed_document])
    while queue:
        current = queue.popleft()
        if max_distance is not None and len(paths[current]) - 1 >= max_distance:
            continue
        # 정렬: 거리가 같은 경로가 여럿이면 이름순으로 하나를 고른다 (실행할 때마다 같은 결과가 나오게)
        for referrer in sorted(graph.get(current, ())):
            if referrer in paths or referrer in skip:
                continue
            paths[referrer] = (*paths[current], referrer)
            if referrer not in no_transit:
                queue.append(referrer)
    del paths[changed_document]   # 자기 자신까지의 경로(거리 0)는 판정 재료가 아니다
    return paths


def hub_documents(graph: ReferenceGraph, min_references: int) -> set[str]:
    """다른 문서를 min_references개 이상 참조하는 문서 (요구사항정의서·테스트케이스처럼 ID를 두루 언급하는 문서)."""
    counts = Counter(referrer for referrers in graph.values() for referrer in referrers)
    return {document for document, count in counts.items() if count >= min_references}


def team_reference_paths(
    paths: Mapping[str, tuple[str, ...]],
    team_documents: Mapping[int, Iterable[str]],
) -> dict[int, tuple[str, ...]]:
    """팀 ID → 그 팀 문서 중 바뀐 문서와 가장 가까운 문서까지의 경로. 연결된 문서가 없는 팀은 빠진다."""
    by_team = {}
    for team_id, documents in team_documents.items():
        # 거리 → 이름 순으로 가장 앞의 것 (같은 거리면 결과가 흔들리지 않게)
        reachable = sorted((len(paths[doc]), doc) for doc in documents if doc in paths)
        if reachable:
            by_team[team_id] = paths[reachable[0][1]]
    return by_team


def team_followed_documents(
    graph: ReferenceGraph,
    changed_document: str,
    team_documents: Mapping[int, Iterable[str]],
    *,
    skip: Collection[str] = (),
) -> dict[int, tuple[str, ...]]:
    """팀 ID → 바뀐 문서가 바로 참조하는(따르는) 그 팀 문서들. 판정 재료 4-7 문서 상하위 관계 (테스트계획 5단계).

    참조 경로(reference_paths)와 방향이 반대다: 경로는 '바뀐 문서를 참조하는 문서'(바뀐 문서에 기대는 문서)를 찾고,
    여기서는 '바뀐 문서가 참조하는 문서'(바뀐 문서가 기대는 상위 문서)를 찾는다.
        예) 새 테스트케이스가 SFR-012를 언급하고 요구사항정의서가 SFR-012를 정의 → 테스트케이스는 요구사항정의서를 따르는 하위 산출물
    거리 1(바로 참조)만 본다. skip('팀 내부' 문서)은 넣지 않는다. 그런 문서가 없는 팀은 빠진다.
    """
    followed = {document for document, referrers in graph.items() if changed_document in referrers} - set(skip)
    by_team = {}
    for team_id, documents in team_documents.items():
        if names := tuple(sorted(followed.intersection(documents))):
            by_team[team_id] = names
    return by_team
