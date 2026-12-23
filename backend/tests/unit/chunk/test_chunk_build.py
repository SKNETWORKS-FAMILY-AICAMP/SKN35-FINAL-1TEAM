"""청킹 결과를 실제 문서와 결정적인 토큰 카운터로 검사한다."""

from pathlib import Path

import pytest

from app.pipeline.analyze import parser_for_file
from app.pipeline.chunking.chunk import (
    _split_range,
    build_chunks,
    document_input,
)
from app.pipeline.chunking.hashing import embedding_input_hash
from app.pipeline.models import Block, BlockKind, Location, ParsedDocument, TableCell
from app.pipeline.normalizing.mask import mask_document

DOC = Path(__file__).parents[4] / "data/docset/1_문서세트/26.11.19쇼핑몰A/00_프로젝트개요_팀구성.md"
KEY = "test-only-fixed-key"


@pytest.mark.parametrize("source_format", ["pdf", "docx", "xlsx"])
@pytest.mark.parametrize("has_anchor_cell", [True, False])
def test_nested_table_chunk_keeps_its_merged_parent_row_context(source_format, has_anchor_cell):
    parent = Block(
        BlockKind.TABLE_ROW_GROUP,
        Location(index=0, table_row=5),
        "ITEM-04 | 처리 단계",
        table_columns=("항목 ID", "이름", "담당"),
        table_rows=(("ITEM-04", "처리 단계", None),),
        table_cells=(
            TableCell(5, 5, "A5", (0,), "ITEM-04"),
            *((TableCell(5, 5, "B5:C5", (1, 2), "처리 단계"),) if has_anchor_cell else ()),
        ),
    )
    nested = Block(
        BlockKind.TABLE_ROW,
        Location(index=1, table_row=2, parent_table_index=0,
                 parent_table_cell="B5", parent_table_cell_end="C5"),
        "입력 확인",
        table_columns=("조건",),
        table_rows=(("입력 확인",),),
    )

    chunks = build_chunks(ParsedDocument((parent, nested), source_format), len, mask_key=KEY)

    assert len(chunks) == 2
    assert chunks[1].heading == "ITEM-04 처리 단계"
    assert "조건: 입력 확인" in chunks[1].text


@pytest.fixture(scope="module")
def parsed():
    return parser_for_file(DOC).parse(DOC)


@pytest.fixture(scope="module")
def chunks(parsed):
    return build_chunks(parsed, len, mask_key=KEY)


def test_chunk_idx_is_sequential_from_zero(chunks):
    assert chunks and [c.chunk_idx for c in chunks] == list(range(len(chunks)))


def test_chunk_hash_is_embedding_input_hash_of_text(chunks):
    assert all(c.hash == embedding_input_hash(document_input(c.text, c.heading)) and len(c.hash) == 64 for c in chunks)


def test_same_input_gives_same_chunks(parsed, chunks):
    again = build_chunks(parsed, len, mask_key=KEY)
    assert [(c.text, c.hash) for c in again] == [(c.text, c.hash) for c in chunks]


def test_every_chunk_fits_the_limit(chunks):
    assert all(c.token_count == len(document_input(c.text, c.heading)) <= 1024 for c in chunks)


def test_each_chunk_has_sources(chunks):
    assert all(c.sources for c in chunks)


def test_model_input_has_document_prefix():
    assert document_input("x") == "title: none | text: x"


def test_model_input_moves_explicit_heading_and_preserves_body():
    text = "API 목록 > 로그인\n비밀번호 규칙"
    prepared = document_input(text, "API 목록 > 로그인")
    assert prepared == "title: API 목록 > 로그인 | text: 비밀번호 규칙"
    assert document_input(text, "다른 제목") == f"title: none | text: {text}"
    assert document_input("제목\n  ", "제목") == "title: none | text: 제목\n  "
    # Legacy rows were hashed on raw text; never reuse them for a different prompt.
    assert embedding_input_hash(prepared) != embedding_input_hash(text)


def test_heading_and_metadata_shape():
    blocks = (
        Block(BlockKind.PARAGRAPH, Location(page=3), "첫 문단이다.", heading_path=("API 목록", "로그인")),
        Block(BlockKind.PARAGRAPH, Location(page=4), "둘째 문단이다.", heading_path=("API 목록", "로그인")),
    )
    (chunk,) = build_chunks(ParsedDocument(blocks, "pdf"), len, mask_key=KEY)
    assert chunk.heading == "API 목록 > 로그인"
    assert [s.to_dict()["location"] for s in chunk.sources] == [{"page": 3}, {"page": 4}]
    docx = ParsedDocument((Block(BlockKind.PARAGRAPH, Location(index=0), "본문이다."),), "docx")
    (chunk,) = build_chunks(docx, len, mask_key=KEY)
    stored = chunk.sources[0].to_dict()
    assert chunk.heading is None and stored["location"] == {"index": 0}  # 0은 값이므로 남긴다
    assert set(stored) == {"order", "paragraph_hash", "occurrence", "location", "masked_span"}


def test_heading_title_appears_only_once():
    def block(kind, text, *path):
        return Block(kind, Location(index=0), text, heading_path=path)  # 제목 경로는 자기 자신까지

    blocks = (
        block(BlockKind.HEADING, "개요", "개요"),
        block(BlockKind.PARAGRAPH, "본문이다.", "개요"),
        block(BlockKind.HEADING, "부록", "부록"),
        block(BlockKind.HEADING, "빈 절", "부록", "빈 절"),
    )
    chunks = build_chunks(ParsedDocument(blocks, "docx"), len, mask_key=KEY)
    assert [c.text for c in chunks] == ["개요\n본문이다.", "부록\n빈 절"]


def test_larger_target_never_makes_more_chunks(parsed, chunks):
    assert len(build_chunks(parsed, len, mask_key=KEY, target=768)) <= len(chunks)


def test_invalid_arguments_are_rejected(parsed):
    with pytest.raises(ValueError):
        build_chunks(parsed, len, mask_key="")
    with pytest.raises(ValueError):
        build_chunks(parsed, len, mask_key=KEY, target=2000, max_tokens=1024)


def test_single_model_sources_use_safe_sheet_number_and_prepared_offsets():
    phone = "010-4827-9361"
    block = Block(BlockKind.PARAGRAPH, Location(sheet=phone, row=7), f"Contact: {phone}")
    prepared, _ = mask_document(ParsedDocument((block,), "xlsx"), KEY)
    (chunk,) = build_chunks(prepared, len, mask_key=KEY)
    (source,) = chunk.sources
    assert phone not in chunk.text and source.location.sheet is None
    assert source.location.row == 7 and source.location.sheet_number == 1
    assert source.masked_span == (0, len(prepared.blocks[0].text))
    assert source.masked_span[1] > len(block.text)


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

    (chunk,) = build_chunks(raw, len, mask_key=KEY, source_is_original=True)
    (source,) = chunk.sources
    assert phone not in chunk.text and source.location.sheet is None
    assert source.location.sheet_number == 2
    assert source.original_span == (0, len(sheet["A1"].value))
    assert source.masked_span[1] > source.original_span[1]


def test_short_label_before_table_becomes_table_title():
    """표 앞 '요청 항목' 같은 라벨은 따로 청크가 되지 않고 그 표 청크의 제목 접두어가 된다."""
    path = ("3. 인터페이스 상세", "IF-001 회원가입")

    def row(number, *values):  # 표 번호는 위치(table_key)로 매겨진다 → 표마다 위치를 달리한다
        return Block(BlockKind.TABLE_ROW, Location(index=number * 10), " | ".join(values), heading_path=path,
                     table_columns=("항목명", "타입"), table_rows=(values,))

    blocks = (
        Block(BlockKind.PARAGRAPH, Location(index=0), "요청 항목", heading_path=path),
        row(1, "email", "String"),
        Block(BlockKind.PARAGRAPH, Location(index=1), "응답 항목:", heading_path=path),
        row(2, "memberId", "Long"),
        # 문장으로 끝나는 문단은 라벨이 아니라 본문이다
        Block(BlockKind.PARAGRAPH, Location(index=2), "오류는 아래 표를 따른다.", heading_path=path),
        row(3, "E101", "필수 누락"),
    )
    chunks = build_chunks(ParsedDocument(blocks, "docx"), len, mask_key=KEY)
    texts = [c.text for c in chunks]
    assert not any(t.endswith(("\n요청 항목", "\n응답 항목:")) for t in texts)
    assert chunks[0].heading == "3. 인터페이스 상세 > IF-001 회원가입 > 요청 항목"
    assert chunks[1].heading == "3. 인터페이스 상세 > IF-001 회원가입 > 응답 항목"
    assert any("오류는 아래 표를 따른다." in t for t in texts)
