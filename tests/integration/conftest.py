"""Каждый тест владеет только случайной новой схемой; public не очищается."""

import os
from uuid import uuid4

import pytest
import pytest_asyncio
import sqlalchemy as sa

from gymbot.storage.database import make_engine
from gymbot.storage.migrate import upgrade


@pytest_asyncio.fixture
async def database():
    url = os.environ.get("GYMBOT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Для интеграции требуется отдельная синтетическая PostgreSQL 17.")
    schema = "gymbot_test_" + uuid4().hex
    admin = make_engine(url)
    async with admin.begin() as connection:
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = make_engine(url, options=f"-csearch_path={schema}")
    try:
        await upgrade(engine)
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()
