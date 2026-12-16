"""파이프라인 단계들이 주고받는 데이터 상자 (순수 Python)"""

# 파이프라인 단계들이 서로 주고받는 데이터의 모양(데이터 클래스)을 정의합니다. 
# 추출·비교·판정 사이에서 오가는 값 객체입니다.


from dataclasses import dataclass, replace
from enum import Enum


class BlockKind(str, Enum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE_TITLE = "table_title"
    TABLE_HEADER = "table_header"
    TABLE_ROW = "table_row"
    TABLE_ROW_GROUP = "table_row_group"     # 병합 셀 그룹

    @property
    def is_table(self) -> bool:
        return self.value.startswith("table_")


@dataclass(frozen=True)
class Location:
    """원본 위치. 형식에 해당하는 항목만 채운다. 출처 표시용이며 비교 키가 아니다."""
    page: int | None = None     #pdf
    slide: int |  None = None   #pptx
    sheet: str | None = None    #xlsx 시트명
    row: int | None = None      #xlsx 행 번호
    index: int | None = None    #Docx, md, txt, hwpx 문단 번호
    end_row:int | None = None   #Xlsx 그룹의 마지막 행
    parent_table_index: int | None = None  # DOCX 중첩 표를 담는 바깥 표
    parent_table_cell: str | None = None  # DOCX 바깥 표의 셀 주소 (예: A2)
    parent_table_cell_end: str | None = None    # 안쪽 표의 병합 셀의 마지막 행
    table_row: int | None = None  # DOCX 표의 원본 행 번호
    table_end_row: int | None = None
    sheet_number: int | None = None  # 1-based workbook order, including skipped sheets

    @property
    def table_key(self) -> tuple[int | None, int | None, str | None, int | None]:
        return self.page, self.slide, self.sheet, self.index

# 셀 하나의 값과 위치
@dataclass(frozen=True)
class TableCell:
    row: int
    end_row: int
    range: str
    column_indexes: tuple[int, ...]  # table_columns의 0-based 인덱스
    value: str


@dataclass(frozen=True)
class Block:
    """파서가 뽑은 항목. 원문 그대로이며 해시는 아직 없다."""
    kind: BlockKind
    location: Location      #위치
    text: str               # 원문 
    heading_path: tuple[str, ...] = ()      #제목 경로
    context: str = ""        #표 헤더, 시트명 등 검색용 접두 정보
    table_columns: tuple[str, ...] = ()
    table_rows: tuple[tuple[str | None, ...], ...] = ()  # table_columns 순서, 빈 셀은 None
    table_reference_text: str | None = None     # 	중첩 표 참조를 넣은 출력용 문장
    table_number: int | None = None     # 표 번호
    table_column_spans: tuple[tuple[int, int], ...] = ()  # 원본 격자의 [시작, 끝) 열
    table_cells: tuple[TableCell, ...] = ()     # 개별 셀의 원본 주소와 값
    list_id: str | None = None  # 문서 내 목록 식별자


@dataclass(frozen=True)
class ParsedDocument:
    """파일 하나를 파싱한 결과 전체"""
    blocks: tuple[Block, ...]       #list 대신 tuple
    source_format: str      #pdf | docx | pptx | xlsx
    warnings: tuple[str, ...] = ()      #파싱 중 경고(스캔본 의심, 병합셀 등)
    # 숨긴 행에만 있는 블록. 검색·화면에는 쓰지 않고, 행을 숨기거나 숨긴 행을 넣은 것을 변경으로 보지 않는 데만 쓴다 (diff 경계 X-02·X-03)
    hidden_blocks: tuple[Block, ...] = ()

    def __post_init__(self) -> None:
        tables = {}
        numbered = []
        for block in self.blocks:
            table_number = None
            if block.kind.is_table:
                key = block.location.table_key
                # PDF·PPTX에서 이어지는 표는 페이지나 슬라이드가 바뀌어도 문서 내 인덱스를 유지한다.
                if self.source_format in {"pdf", "pptx"} and block.location.index is not None:
                    key = (None, None, *key[2:])
                table_number = tables.setdefault(key, len(tables) + 1)
            numbered.append(replace(block, table_number=table_number))
        object.__setattr__(self, "blocks", tuple(numbered))





# ───────────── 청킹 이후 결과 (10단계~) ─────────────

@dataclass(frozen=True)
class Paragraph:
    """정규화·마스킹을 마친 문단. 변경 분석(diff)의 비교 단위."""
    order: int                       # 문서 안 순번
    text: str                        # 정규화·마스킹된 텍스트
    hash: str                        # 문단 해시 (text 기준)
    occurrence: int                  # 같은 해시의 등장 순번 → (hash, occurrence)로 구분
    location: Location               # 출처 구간
    is_noise: bool = False           # 노이즈 필터 결과 (11단계)
    injection_flag: bool = False     # 프롬프트 인젝션 의심 표시 (9단계)


@dataclass(frozen=True)
class Entity:
    """문서에서 찾은 산출물 ID 하나와 그 자리 (CHG-02, pipeline/entities/extract.py).
    같은 ID가 여러 문단에 나오면 문단마다 하나씩 (수정 후보 위치를 보여 주려고)."""
    id: str                          # 매칭 키: "SFR-012", "TB_ORDER", "TB_ORDER.DLV_FEE", "/api/v1/orders"
    kind: str                        # 접두어 "SFR"·"IF"… 또는 "TB" | "COLUMN" | "API"
    group: str                       # 요구사항 | 프로세스 | 화면 | 인터페이스 | 테이블 | UI | 테스트 | API
    role: str                        # "define"(제목·표 행 키에 있음 = 이 문서가 정의) | "mention"(참조)
    block_order: int                 # ParsedDocument.blocks 위치 (원문 문단을 찾아감)
    location: str                    # 화면용 위치 (diff 위치 표시와 같은 형식, 예: "3. 주문 API > IF-021")
    from_range: bool = False         # 'IF-025 ~ IF-031'을 펼쳐서 얻은 중간 번호 (글자로는 안 나옴)


# 변경 행(diff.to_rows) 열 이름. 정답 시트와 같은 한국어 키이고, 분석 기록·API 응답·판정·요약 입력이 모두 이 키로 읽는다
ROW_TYPE = "유형"        # 추가 | 삭제 | 수정 | 이동, 표현만 바뀌면 "수정 (표현 수정)", 글은 그대로 두고 표시만 그으면 "삭제 표시(취소선)" | "변경 표시(빨간 글씨)"
ROW_LOCATION = "위치"
ROW_ITEM = "항목"        # 표의 열 이름 (문단이면 "")
ROW_BEFORE = "이전 값"
ROW_AFTER = "이후 값"
