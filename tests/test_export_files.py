import csv
from decimal import Decimal
from io import BytesIO, StringIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from gymbot.reports.export_files import HEADERS, render_export

ROWS = [
    (
        "2026-10-25 01:30",
        "Europe/Moscow",
        '=HYPERLINK("x")',
        'Тяга; "А"\n🦾',
        1,
        3,
        "  +7",
        "12×2,5 кг",
        "Выполнен",
        12,
        Decimal("2.50"),
        30,
        None,
    ),
    (
        "2026-10-25 01:31",
        "Europe/Moscow",
        "Силовая",
        "https://example.org",
        2,
        1,
        "'=текст",
        "=свободный текст",
        "Выполнен",
        Decimal("12345678901234567"),
        None,
        None,
        None,
    ),
]
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def test_csv_russian_excel_and_untrusted_text():
    data = render_export("csv", iter(ROWS))
    assert data.startswith(b"\xef\xbb\xbf")
    header, first, second = csv.reader(
        StringIO(data.decode("utf-8-sig")), delimiter=";"
    )
    assert header == list(HEADERS)
    assert first[2:4] == ["'" + ROWS[0][2], ROWS[0][3]]
    assert first[6] == "'  +7"
    assert first[9:] == ["12", "2,50", "30", ""]
    assert second[6:8] == ["''=текст", "'=свободный текст"]
    assert second[9] == "12345678901234567"


def test_excel_safe_typed_cells_and_precision():
    with ZipFile(BytesIO(render_export("xlsx", iter(ROWS)))) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        strings = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        assert not sheet.findall(".//s:f", NS)
        assert not sheet.findall(".//s:hyperlink", NS)
        assert not any("externalLinks" in name for name in archive.namelist())
        shared = ["".join(el.itertext()) for el in strings]
        cells = {c.attrib["r"]: c for c in sheet.findall(".//s:c", NS)}

        def value(address):
            cell = cells[address]
            raw = cell.findtext("s:v", namespaces=NS)
            return shared[int(raw)] if cell.get("t") == "s" else Decimal(raw)

        assert value("C2") == ROWS[0][2]
        assert value("D2") == ROWS[0][3]
        assert value("G2") == "  +7"
        assert value("K2") == Decimal("2.5")
        assert value("J3") == "12345678901234567"
        assert "M2" not in cells


def test_rejects_silent_excel_truncation():
    row = list(ROWS[0])
    row[3] = "🦾" * 16384
    with pytest.raises(ValueError, match="ячейку Excel"):
        render_export("xlsx", [row])
