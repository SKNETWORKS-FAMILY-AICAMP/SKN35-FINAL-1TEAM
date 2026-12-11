from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core.exceptions import AppError
from app.organizations import rules, service
from app.organizations.models import UserLevel
from app.safety.guardrails.doc_guard.exceptions import FileRejectedError


def employee_file():
    workbook = load_workbook(BytesIO(rules.build_import_template(["개발"])))
    sheet = workbook.active
    sheet.append(["직원", "first@example.com", "개발", " "])
    sheet.append([None, None, None, None])
    sheet.append([" ", None, None, None])
    sheet.append([None, "second@example.com", None, None])
    sheet.append(['="이름"'])
    sheet.append(["직원", "third@example.com", "개발", '="매니저"'])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def modified_file(case):
    sheet = "xl/worksheets/sheet1.xml"
    output = BytesIO()
    with ZipFile(BytesIO(employee_file())) as source, ZipFile(output, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == sheet:
                if case == "invalid_xml":
                    data = b"<"
                elif case == "encoding":
                    data = b'<?xml version="1.0" encoding="UNKNOWN-ENCODING"?>' + data
                elif case == "short_range":
                    assert b"A1:D7" in data
                    data = data.replace(b"A1:D7", b"A1:D2")
            target.writestr(name, data)
        if case == "compression":
            target.getinfo(sheet).compress_type = 99
        elif case == "macro":
            target.writestr("xl/vbaProject.bin", b"test")
    return output.getvalue()


def test_short_sheet_range_preserves_all_employees_and_row_numbers():
    assert rules.read_import_file(
        modified_file("short_range")
    ) == rules.read_import_file(employee_file())


def test_blank_rows_and_formulas():
    rows = rules.read_import_file(employee_file())
    rules.validate_import_rows(
        rows,
        email_domain="example.com",
        dept_ids_by_name={"개발": 1},
        registered_emails=set(),
    )
    assert [row.row_number for row in rows] == [2, 5, 6, 7]
    assert rows[0].user_type == UserLevel.LIMITED
    assert not rows[0].errors
    assert rows[1].errors == ["이름을 적어 주세요.", "부서를 적어 주세요."]
    assert any("수식" in error for error in rows[2].errors)
    assert any("수식" in error for error in rows[3].errors)
    assert rows[3].user_type is None


@pytest.mark.asyncio
@pytest.mark.parametrize("upload", [service.preview_user_import, service.import_users])
@pytest.mark.parametrize(
    "case, message",
    [
        ("invalid_xml", "엑셀 파일을 읽을 수 없습니다"),
        ("compression", "엑셀 파일을 읽을 수 없습니다"),
        ("encoding", "엑셀 파일을 읽을 수 없습니다"),
        ("macro", "매크로"),
    ],
)
async def test_import_rejects_invalid_files_before_db(
    monkeypatch, upload, case, message
):
    scanner = Mock()
    scanner.scan.return_value = None
    monkeypatch.setattr(service, "make_scanner", Mock(return_value=scanner))
    admin = SimpleNamespace(user_type=UserLevel.ADMIN)
    with pytest.raises(AppError) as error:
        await upload(None, admin, "employees.xlsx", modified_file(case))
    assert error.value.status_code == 400
    assert message in error.value.detail
    scanner.scan.assert_called_once()
    assert not scanner.scan.call_args.args[0].exists()


def test_scanner_rejection_blocks_import(monkeypatch):
    scanner = Mock()
    scanner.scan.return_value = "test-detection"
    monkeypatch.setattr(service, "make_scanner", Mock(return_value=scanner))
    with pytest.raises(FileRejectedError) as error:
        service._check_and_read_import("employees.xlsx", employee_file())
    assert "악성코드" in error.value.detail
