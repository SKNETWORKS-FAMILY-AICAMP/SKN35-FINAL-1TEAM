"""청킹 결과를 실제 문서와 결정적인 토큰 카운터로 검사한다."""

from pathlib import Path

import pytest

from app.pipeline.analyze import parser_for_file
from app.pipeline.chunking.chunk import (
    MODEL_LIMITS,
    ChunkMetadata,
    _split_range,
    build_chunks,
    document_input,
)
from app.pipeline.chunking.hashing import embedding_input_hash
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument
from app.pipeline.normalizing.mask import mask_document

DOC = Path(__file__).parents[4] / "data/docset/1_문서세트/26.11.19쇼핑몰A/00_프로젝트개요_팀구성.md"
KEY = "test-only-fixed-key"


@pytest.fixture(scope="module")
def counters():
    return dict.fromkeys(MODEL_LIMITS, len)


@pytest.fixture(scope="module")
def parsed():
    return parser_for_file(DOC).parse(DOC)


@pytest.fixture(scope="module")
def chunks(parsed, counters):
    return build_chunks(parsed, counters, mask_key=KEY)


def test_chunk_idx_is_sequential_from_zero(chunks):
    assert chunks and [c.chunk_idx for c in chunks] == list(range(len(chunks)))


def test_chunk_hash_is_embedding_input_hash_of_text(chunks):
    assert all(c.hash == embedding_input_hash(c.text) and len(c.hash) == 64 for c in chunks)


def test_same_input_gives_same_chunks(parsed, counters, chunks):
    again = build_chunks(parsed, counters, mask_key=KEY)
    assert [(c.text, c.hash) for c in again] == [(c.text, c.hash) for c in chunks]


def test_every_chunk_fits_every_model(chunks):
    assert all(c.token_counts[m] <= 1024 for c in chunks for m in MODEL_LIMITS)


def test_each_chunk_has_sources(chunks):
    assert all(c.sources for c in chunks)


def test_only_gemma_gets_document_prefix(chunks):
    c = chunks[0]
    assert c.input_for("bge-m3") == c.text == c.input_for("text-embedding-3-small")
    assert c.input_for("embeddinggemma") == f"title: none | text: {c.text}"
    assert document_input("embeddinggemma", "x").startswith("title: none | text: ")


def test_cache_key_is_model_configuration_input_hash(chunks):
    c = chunks[0]
    assert c.cache_key("bge-m3", "cfg") == ("bge-m3", "cfg", embedding_input_hash(c.text))
    # 젬마는 접두어가 붙은 입력으로 해시하므로 모델끼리 키가 다르다
    assert c.cache_key("embeddinggemma", "cfg")[2] != c.cache_key("bge-m3", "cfg")[2]


def test_metadata_is_attached(parsed, counters):
    meta = ChunkMetadata(document_id=1, version_id=2, version_number=3, project_id=4,
                         project_team_id=5, document_grade=None)
    assert all(c.metadata == meta for c in build_chunks(parsed, counters, mask_key=KEY, metadata=meta))


def test_larger_target_never_makes_more_chunks(parsed, counters, chunks):
    assert len(build_chunks(parsed, counters, mask_key=KEY, target=768)) <= len(chunks)


def test_invalid_arguments_are_rejected(parsed, counters):
    with pytest.raises(ValueError):
        build_chunks(parsed, counters, mask_key="")
    with pytest.raises(ValueError):
        build_chunks(parsed, counters, mask_key=KEY, target=2000, max_tokens=1024)
    with pytest.raises(ValueError):
        build_chunks(parsed, {"unsupported": len}, mask_key=KEY)
    with pytest.raises(ValueError):
        document_input("unknown-model", "x")


def test_single_model_sources_use_safe_sheet_number_and_prepared_offsets():
    phone = "010-4827-9361"
    block = Block(BlockKind.PARAGRAPH, Location(sheet=phone, row=7), f"Contact: {phone}")
    prepared, _ = mask_document(ParsedDocument((block,), "xlsx"), KEY)
    (chunk,) = build_chunks(prepared, {"bge-m3": len}, mask_key=KEY)
    (source,) = chunk.sources
    assert chunk.token_counts == {"bge-m3": len(chunk.text)}
    assert phone not in chunk.text and source.location.sheet is None
    assert source.location.row == 7 and source.sheet_number == 1
    assert source.prepared_span == (0, len(prepared.blocks[0].text))
    assert source.prepared_span[1] > len(block.text)


def test_long_run_probes_near_token_budget():
    value = "가" * 30000
    probe_sizes = []

    def fits(fragment):
        probe_sizes.append(len(fragment))
        return len(fragment) <= 128

    ranges = list(_split_range(value, 0, len(value), fits))
    assert "".join(value[start:end] for start, end in ranges) == value
    assert all(0 < end - start <= 128 for start, end in ranges)
    assert max(probe_sizes) <= 2 * 128


def test_original_source_maps_back_to_approved_file_without_exposing_sheet_name(tmp_path):
    from openpyxl import Workbook

    phone = "010-4827-9361"
    workbook = Workbook()
    workbook.active.sheet_state = "hidden"
    sheet = workbook.create_sheet(phone)
    sheet["A1"] = f"Contact: {phone}"
    path = tmp_path / "sample.xlsx"
    workbook.save(path)
    raw = parser_for_file(path).parse(path)

    (chunk,) = build_chunks(raw, {"bge-m3": len}, mask_key=KEY, source_is_original=True)
    (source,) = chunk.sources
    assert phone not in chunk.text and source.location.sheet is None
    assert source.sheet_number == 2
    assert source.original_span == (0, len(sheet["A1"].value))
    assert source.prepared_span[1] > source.original_span[1]
