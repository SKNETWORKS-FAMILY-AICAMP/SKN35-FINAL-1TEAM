"""직원 엑셀 일괄 등록: 양식 생성·읽기·행 검증 (DB 없이 동작하는 순수 규칙)"""

import zlib
from contextlib import closing
from dataclasses import dataclass, field
from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.xml.constants import MAX_ROW
from pydantic import EmailStr, TypeAdapter, ValidationError

from app.organizations.models import UserLevel

IMPORT_HEADERS = ("이름", "이메일", "부서", "권한")
MAX_IMPORT_ROWS = 500
MAX_IMPORT_FILE_BYTES = 5 * 1024 * 1024
MAX_NAME_LENGTH = 50

# 엑셀에 적는 권한 값 (ADMIN은 엑셀로 지정할 수 없음)
LEVEL_BY_LABEL = {
    "일반": UserLevel.LIMITED,
    "매니저": UserLevel.MANAGER,
    "LIMITED": UserLevel.LIMITED,
    "MANAGER": UserLevel.MANAGER,
}
ADMIN_LABELS = {"관리자", "ADMIN"}

# 엑셀에서 열면 수식으로 실행되는 시작 문자 (수식 인젝션 방지)
FORMULA_PREFIXES = ("=", "+", "-", "@")

_email_adapter = TypeAdapter(EmailStr)


class ImportFileError(ValueError):
    """파일 자체를 읽을 수 없거나 양식이 다를 때"""


@dataclass
class ImportRow:
    row_number: int
    name: str
    email: str
    dept_name: str
    user_type: UserLevel | None
    errors: list[str] = field(default_factory=list)


# 샘플 양식 생성: 첫 시트는 작성용, 두 번째 시트는 현재 부서 목록과 작성 안내
def build_import_template(dept_names: list[str]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "직원 목록"
    sheet.append(IMPORT_HEADERS)

    header_fill = PatternFill("solid", fgColor="DDE3EA")
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill

    for column, width in zip("ABCD", (14, 30, 18, 10), strict=True):
        sheet.column_dimensions[column].width = width
    sheet.freeze_panes = "A2"

    guide = workbook.create_sheet("부서 목록·작성 안내")
    guide.append(["등록된 부서"])
    guide["A1"].font = Font(bold=True)
    for name in dept_names:
        guide.append([name])
    guide.column_dimensions["A"].width = 24
    guide.column_dimensions["C"].width = 70

    notes = [
        "작성 안내",
        "1. 첫 번째 시트 2행부터 직원 한 명씩 적습니다. (1행 제목은 지우거나 바꾸지 마세요)",
        "2. 이메일은 회사 메일만 등록할 수 있습니다.",
        "3. 부서는 왼쪽 '등록된 부서'에 있는 이름을 그대로 적습니다.",
        "4. 권한은 '일반' 또는 '매니저'입니다. 비워 두면 '일반'으로 등록됩니다.",
        f"5. 한 번에 최대 {MAX_IMPORT_ROWS}명까지 등록할 수 있습니다.",
        "6. 등록된 직원에게는 비밀번호 설정 메일이 발송됩니다.",
        "7. 수식은 사용할 수 없습니다. 계산 결과를 값으로 붙여 넣어 주세요.",
    ]
    for row, text in enumerate(notes, start=1):
        guide.cell(row=row, column=3, value=text)
    guide["C1"].font = Font(bold=True)

    # 부서·권한 칸은 드롭다운으로 고르게 함 (직접 입력도 가능, 업로드할 때 다시 검증)
    last_row = MAX_IMPORT_ROWS + 1
    if dept_names:
        dept_list = DataValidation(
            type="list",
            formula1=f"='부서 목록·작성 안내'!$A$2:$A${len(dept_names) + 1}",
            allow_blank=True,
            showErrorMessage=False,
        )
        dept_list.add(f"C2:C{last_row}")
        sheet.add_data_validation(dept_list)

    level_list = DataValidation(
        type="list", formula1='"일반,매니저"', allow_blank=True, showErrorMessage=False
    )
    level_list.add(f"D2:D{last_row}")
    sheet.add_data_validation(level_list)

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


# 권한 칸 값을 (권한, 오류 문구)로 변환. 비어 있으면 일반
def _parse_level(level: str) -> tuple[UserLevel | None, str | None]:
    if not level:
        return UserLevel.LIMITED, None

    key = level.upper()

    if key in LEVEL_BY_LABEL:
        return LEVEL_BY_LABEL[key], None

    if key in ADMIN_LABELS:
        return None, "ADMIN 권한은 엑셀로 지정할 수 없습니다."

    return None, "권한은 '일반' 또는 '매니저'로 적어 주세요."


# 업로드한 엑셀의 첫 시트를 읽어 행 목록으로 변환 (빈 행은 건너뜀)
def read_import_file(content: bytes) -> list[ImportRow]:
    try:
        with closing(
            load_workbook(BytesIO(content), read_only=True, data_only=False)
        ) as workbook:
            return _read_employee_sheet(workbook.worksheets[0])
    except ImportFileError:
        raise
    except (
        BadZipFile,
        EOFError,
        LookupError,  # 알 수 없는 XML 인코딩, 누락된 시트·ZIP 항목
        NotImplementedError,  # 지원하지 않는 ZIP 압축 방식
        OSError,
        OverflowError,
        ParseError,
        SyntaxError,
        TypeError,
        ValueError,
        zlib.error,
    ) as exc:
        raise ImportFileError(
            "엑셀 파일을 읽을 수 없습니다. .xlsx 파일인지 확인해 주세요."
        ) from exc


def _read_employee_sheet(sheet) -> list[ImportRow]:
    # 잘못 기록된 시트 범위를 무시하고 엑셀의 행 한도 안에서 실제 데이터를 읽는다.
    rows = sheet.iter_rows(max_col=len(IMPORT_HEADERS), max_row=MAX_ROW)
    header = tuple(_cell_text(cell.value) for cell in next(rows, ()))

    if header != IMPORT_HEADERS:
        raise ImportFileError(
            "양식이 다릅니다. 샘플 양식을 내려받아 1행 제목을 그대로 두고 작성해 주세요."
        )

    result: list[ImportRow] = []
    for row_number, row in enumerate(rows, start=2):
        cells = [_cell_text(cell.value) for cell in row]
        if not any(cells):
            continue

        if len(result) >= MAX_IMPORT_ROWS:
            raise ImportFileError(
                f"한 번에 최대 {MAX_IMPORT_ROWS}명까지 등록할 수 있습니다."
            )

        name, email, dept_name, level = cells
        # 수식의 캐시 유무와 관계없이 수식만 있는 행도 오류로 표시한다.
        errors = [
            f"{label} 칸의 수식을 값으로 붙여 넣어 주세요."
            for label, cell in zip(IMPORT_HEADERS, row, strict=True)
            if cell.data_type == "f"
        ]
        user_type = None
        if row[3].data_type != "f":
            user_type, level_error = _parse_level(level)
            if level_error:
                errors.append(level_error)
        result.append(
            ImportRow(
                row_number=row_number,
                name=name,
                email=email.lower(),
                dept_name=dept_name,
                user_type=user_type,
                errors=errors,
            )
        )

    if not result:
        raise ImportFileError(
            "등록할 직원이 없습니다. 2행부터 직원 정보를 적어 주세요."
        )

    return result


# 행마다 이름·이메일·부서를 검증해 errors에 사유를 채움
def validate_import_rows(
    rows: list[ImportRow],
    *,
    email_domain: str,
    dept_ids_by_name: dict[str, int],
    registered_emails: set[str],
) -> None:
    seen_emails: set[str] = set()

    for row in rows:
        errors: list[str] = []

        if any(
            text.startswith(FORMULA_PREFIXES)
            for text in (row.name, row.email, row.dept_name)
        ):
            errors.append("=, +, -, @ 로 시작하는 값은 등록할 수 없습니다.")

        if not row.name:
            errors.append("이름을 적어 주세요.")
        elif len(row.name) > MAX_NAME_LENGTH:
            errors.append(f"이름은 {MAX_NAME_LENGTH}자 이하로 적어 주세요.")

        if not row.email:
            errors.append("이메일을 적어 주세요.")
        else:
            try:
                _email_adapter.validate_python(row.email)
            except ValidationError:
                errors.append("이메일 형식이 올바르지 않습니다.")
            else:
                if row.email.rsplit("@", 1)[1] != email_domain:
                    errors.append(f"회사 메일(@{email_domain})만 등록할 수 있습니다.")
                elif row.email in seen_emails:
                    errors.append("파일 안에 같은 이메일이 있습니다.")
                elif row.email in registered_emails:
                    errors.append("이미 가입된 이메일입니다.")
            seen_emails.add(row.email)

        if not row.dept_name:
            errors.append("부서를 적어 주세요.")
        elif row.dept_name not in dept_ids_by_name:
            errors.append(f"'{row.dept_name}' 부서가 없습니다.")

        # 읽을 때 확인한 수식·권한 오류를 뒤에 붙임
        row.errors = errors + row.errors
