"""판정 재료 5: 문서 간 참조 관계·경로 (pipeline/entities/references.py)."""

from app.pipeline.entities.references import (
    build_reference_graph,
    hub_documents,
    reference_paths,
    team_reference_paths,
)
from app.pipeline.models import Entity


def _entity(entity_id: str, role: str) -> Entity:
    return Entity(id=entity_id, kind=entity_id.split("-")[0], group="", role=role, block_order=0, location="")


# 요구사항(SFR 정의) ← 인터페이스(SFR 참조, IF 정의) ← 테스트(IF 참조)
# 화면은 아무도 정의하지 않은 ID만 참조, 내부메모(팀 내부)는 요구사항을 참조
DOCS = {
    "요구사항": [_entity("SFR-001", "define"), _entity("SFR-001", "mention")],   # 자기 참조는 무시
    "인터페이스": [_entity("SFR-001", "mention"), _entity("IF-001", "define")],
    "테스트": [_entity("IF-001", "mention")],
    "화면": [_entity("SCR-999", "mention")],
    "내부메모": [_entity("SFR-001", "mention"), _entity("IF-001", "define")],
}


def test_graph_links_mentions_to_definers_without_self_loops():
    graph = build_reference_graph(DOCS)
    assert graph["요구사항"] == {"인터페이스", "내부메모"}
    assert graph["인터페이스"] == {"테스트"}
    assert graph["내부메모"] == {"테스트"}   # IF-001을 두 문서가 정의하면 둘 다와 잇는다
    assert "화면" not in set().union(*graph.values())


def test_shortest_paths_follow_referrers_and_avoid_private_documents():
    graph = build_reference_graph(DOCS)
    paths = reference_paths(graph, "요구사항")
    assert paths["인터페이스"] == ("요구사항", "인터페이스")   # 거리 1
    # 거리 2 경로가 둘(인터페이스·내부메모 경유)이면 이름순으로 하나를 고정해 고른다 ('내' < '인')
    assert paths["테스트"] == ("요구사항", "내부메모", "테스트")
    assert "화면" not in paths and "요구사항" not in paths

    # 팀 내부 문서를 건너뛰면 공개 문서로 돌아가는 경로를 찾는다 (경로째 지우지 않는다)
    private = reference_paths(graph, "요구사항", skip={"내부메모"})
    assert "내부메모" not in private and private["테스트"] == ("요구사항", "인터페이스", "테스트")
    assert reference_paths(graph, "요구사항", skip={"인터페이스", "내부메모"}) == {}
    assert set(reference_paths(graph, "요구사항", max_distance=1)) == {"인터페이스", "내부메모"}


def test_team_gets_its_closest_document():
    paths = reference_paths(build_reference_graph(DOCS), "요구사항")
    by_team = team_reference_paths(paths, {1: ["테스트", "인터페이스"], 2: ["화면"], 3: []})
    assert by_team == {1: ("요구사항", "인터페이스")}


def test_hub_is_reached_but_not_used_as_transit():
    # 허브(SFR·IF 둘 다 참조) ← 바뀐 문서 SFR을 거쳐 '설계'(HUB-001 참조)가 거리 2로 닿던 길을 끊는다
    docs = {
        "요구": [_entity("SFR-001", "define")],
        "인터페이스": [_entity("IF-001", "define")],
        "허브": [_entity("SFR-001", "mention"), _entity("IF-001", "mention"), _entity("HUB-001", "define")],
        "설계": [_entity("HUB-001", "mention")],
    }
    graph = build_reference_graph(docs)
    hubs = hub_documents(graph, 2)
    assert hubs == {"허브"}
    assert reference_paths(graph, "요구")["설계"] == ("요구", "허브", "설계")
    paths = reference_paths(graph, "요구", no_transit=hubs)
    assert paths["허브"] == ("요구", "허브")   # 허브 자신은 그대로 닿는다 (허브를 가진 팀은 거리 1)
    assert "설계" not in paths
