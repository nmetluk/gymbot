"""Guard берётся до cursor, budget и строк пользовательских данных.

Обычные команды/worker совместимы (shared), удаление/replay/fence исключительны.
HTTP не удерживает guard. Повышение уже взятой shared-блокировки запрещено.
Owner команды — NO KEY UPDATE, совместимый с FK KEY SHARE события worker.
"""

import sqlalchemy as sa

from gymbot.safety import SafeError


async def mutation_guard(connection, *, exclusive=False):
    current = connection.sync_connection.get_transaction()
    previous = connection.info.get("gymbot_mutation_guard")
    if current is not None and previous and previous[0] is current:
        if exclusive and not previous[1]:
            raise SafeError("Исключительная операция требует новой транзакции.")
        return
    function = "pg_advisory_xact_lock" + ("" if exclusive else "_shared")
    await connection.execute(
        sa.text(
            f"SELECT {function}(hashtextextended('gymbot:mutation:v1:' "
            "|| coalesce(current_schema(),''),0))"
        )
    )
    connection.info["gymbot_mutation_guard"] = (
        connection.sync_connection.get_transaction(),
        exclusive,
    )
