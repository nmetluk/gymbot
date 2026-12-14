"""Два безопасных файла одного плана, включая пустые строки и ограничения."""

import csv
from io import BytesIO, StringIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from gymbot.catalog import program_export
from gymbot.catalog.program_export import file_snapshot
from gymbot.catalog.repository import CatalogError
from gymbot.reports.export_data import render_document
from gymbot.reports.export_files import PROGRAM


def sample_plan():
    return {
        "program": {"name": '=План; "Зал"', "version": 4},
        "exercises": [
            {"key": "e1", "name": "+Первая", "description": "Сделай\nподход"},
            {"key": "e2", "name": "+Первая", "description": ""},
        ],
        "slots": [
            {"position": 1, "exercise": "e1", "rest": 90, "sets": ["010", "010"]},
            {"position": 2, "exercise": "e1", "rest": None, "sets": ["15 сек"]},
            {"position": 3, "exercise": "e2", "rest": 0, "sets": []},
        ],
    }


def test_csv_preserves_plan_version_duplicates_empty_slots_and_rest():
    data = file_snapshot(sample_plan(), "private-program-id", "csv")
    assert data["count"] == 4
    raw = render_document(data)
    assert b"private-program-id" not in raw
    header, *rows = csv.reader(StringIO(raw.decode("utf-8-sig")), delimiter=";")
    assert header == list(PROGRAM.headers)
    assert rows == [
        ['\'=План; "Зал"', "4", "1", "'+Первая", "Сделай\nподход", "90 с", "1", "010"],
        ['\'=План; "Зал"', "4", "1", "'+Первая", "Сделай\nподход", "90 с", "2", "010"],
        [
            '\'=План; "Зал"',
            "4",
            "2",
            "'+Первая",
            "Сделай\nподход",
            "По умолчанию",
            "1",
            "15 сек",
        ],
        ['\'=План; "Зал"', "4", "3", "'+Первая", "", "Выключен", "", ""],
    ]


def test_excel_uses_typed_numbers_literal_strings_and_no_external_links():
    data = file_snapshot(sample_plan(), "private-program-id", "xlsx")
    with ZipFile(BytesIO(render_document(data))) as z:
        assert not any("externalLink" in name for name in z.namelist())
        assert 'name="Программа"' in z.read("xl/workbook.xml").decode()
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        assert not sheet.findall(".//{*}f")
        shared = [
            "".join(el.itertext())
            for el in ET.fromstring(z.read("xl/sharedStrings.xml"))
        ]
        cells = {c.attrib["r"]: c for c in sheet.findall(".//{*}c")}
        assert cells["B2"].findtext("{*}v") == "4" and "t" not in cells["B2"].attrib
        assert cells["G3"].findtext("{*}v") == "2"
        for addr, text in {
            "A2": '=План; "Зал"',
            "E2": "Сделай\nподход",
            "H2": "010",
        }.items():
            assert cells[addr].get("t") == "s"
            assert shared[int(cells[addr].findtext("{*}v"))] == text
        assert "H5" not in cells


def test_empty_program_keeps_its_identity():
    plan = sample_plan()
    plan["slots"] = []
    (row,) = file_snapshot(plan, "private-program-id", "xlsx")["rows"]
    assert row == [plan["program"]["name"], 4] + [None] * 6


def test_expansion_and_excel_limits_are_explicit(monkeypatch):
    plan = sample_plan()
    plan["slots"] = [dict(plan["slots"][0], sets=["5"] * 100)]
    plan["exercises"][0]["description"] = "А" * 250
    monkeypatch.setattr(program_export, "MAX_SNAPSHOT_BYTES", 4000)
    with pytest.raises(CatalogError, match="Объём текста"):
        file_snapshot(plan, "x", "csv")
    monkeypatch.setattr(program_export, "MAX_SNAPSHOT_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(program_export, "MAX_ROWS", 10)
    with pytest.raises(CatalogError, match="строк"):
        file_snapshot(plan, "x", "csv")
    plan["slots"][0]["sets"] = ["5"]
    plan["exercises"][0]["description"] = "🦾" * 16384
    with pytest.raises(CatalogError, match="Выберите CSV"):
        file_snapshot(plan, "x", "xlsx")
    assert file_snapshot(plan, "x", "csv")["rows"][0][4] == "🦾" * 16384
