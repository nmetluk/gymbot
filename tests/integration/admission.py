"""Явный допуск для тестов потерянного ответа уже разрешённого HTTP."""


async def admitted_claim(worker, frame):
    assert await worker.lifecycle.acquire_send()
    try:
        admitted = await worker._admit(frame)
        assert admitted
        return admitted
    finally:
        await worker.lifecycle.release_send()
