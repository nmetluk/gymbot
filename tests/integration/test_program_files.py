"""Документы плана через штатную панель и Telegram."""

from io import BytesIO
from zipfile import ZipFile

import pytest

from gymbot.storage.schema import event, program
from tests.integration.test_home_navigation import client as client
from tests.integration.test_results_export import csv_rows, jobs
from tests.integration.test_workouts import rows

pytestmark = pytest.mark.asyncio


async def test_csv_from_private_program_freezes_request_across_restart(client):
    c = client
    await c.build((("010", "010"), ("30 сек",)))
    await c.click("Выгрузить программу")
    token, mid = await c.button("CSV")
    await c.send("/start", user=202)
    await c.update(c.callback(token, mid, user=202))
    assert not await jobs(c)
    c.autoflush = False
    request = c.callback(token, mid)
    await c.update(request)
    assert await c.application.process_update(request) == "duplicate"
    c.clock.advance()
    await c.worker.run_once()
    await c.click("CSV")
    assert len(await jobs(c)) == 1
    assert any(
        item["reason"] == "catalog.program_export_pending"
        for item in await rows(c.engine, event)
    )
    async with c.engine.begin() as conn:
        await conn.execute(program.update().values(name="Переименована"))
    await c.restart()
    await c.flush()
    (job,) = await jobs(c)
    assert job["status"] == "sent" and "rows" not in job["export_payload"]
    sent = c.transport.messages[(101, job["message_id"])]
    assert sent.filename == "program.csv"
    table = csv_rows(sent.document)
    assert [row[0] for row in table[1:]] == ["Круговая"] * 3
    assert [row[2:4] for row in table[1:]] == [["1", "A"], ["1", "A"], ["2", "B"]]
    assert [row[6:] for row in table[1:]] == [
        ["1", "010"],
        ["2", "010"],
        ["1", "30 сек"],
    ]
    if c.api:
        assert c.api.documents == [(101, "program.csv", sent.document)]


async def test_xlsx_empty_program_and_back(client):
    c = client
    await c.new_program("Пустая программа")
    await c.click("Выгрузить программу")
    await c.click("Excel (XLSX)")
    (job,) = await jobs(c)
    sent = c.transport.messages[(101, job["message_id"])]
    assert sent.filename == "program.xlsx"
    with ZipFile(BytesIO(sent.document)) as z:
        assert "Пустая программа" in z.read("xl/sharedStrings.xml").decode()
        assert 'r="C2"' not in z.read("xl/worksheets/sheet1.xml").decode()
    if c.api:
        assert c.api.documents == [(101, "program.xlsx", sent.document)]
    await c.click("Назад")
    assert (await c.current())[0].text.startswith("Пустая программа")
