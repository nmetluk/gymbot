"""Одна транзакция команды; тот же путь используется poller и синтетикой."""

from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from aiogram.types import Update
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.dialogue import Catalogue
from gymbot.catalog.editor import EditorConflict
from gymbot.catalog.journal import navigation_context
from gymbot.catalog.panels import present, resolve
from gymbot.catalog.rendering import clear_notices
from gymbot.catalog.repository import CatalogError
from gymbot.clock import SystemClock
from gymbot.delivery import chat_cleanup
from gymbot.delivery.input_cleanup import enqueue as enqueue_input_cleanup
from gymbot.delivery.progress import refresh as refresh_progress
from gymbot.domain import InputError
from gymbot.safety import Code, Outcome, emit, protected
from gymbot.storage.events import write_event
from gymbot.storage.locks import mutation_guard
from gymbot.storage.schema import (
    account,
    action_key,
    dialog,
    outbox,
    poll_cursor,
    processed_update,
    work_slot,
    work_timer,
)
from gymbot.telegram.commands import KNOWN_COMMANDS
from gymbot.telegram.messages import PRIVATE_ONLY

# Telegram может переиспользовать ID спустя неделю по своему времени.
# Получение могло запоздать до 24 ч; ещё сутки запаса покрывают long polling
# (25 с) и обработку пакета. Не выводим возраст обновления из message.date.
POLL_IDLE_RESET_AFTER = timedelta(days=5)


class Application:
    def __init__(
        self, engine, bot_id: int, clock=None, *, erasure_ledger=None, bot_username=None
    ):
        self.engine = engine
        self.bot_id = bot_id
        self.clock = clock or SystemClock()
        self.erasure_ledger = erasure_ledger
        self.bot_username = bot_username

    async def _cursor(self, connection):
        await mutation_guard(connection)
        from gymbot.operations.gate import require_ready

        await require_ready(connection)
        await connection.execute(
            insert(poll_cursor).values(bot_id=self.bot_id).on_conflict_do_nothing()
        )
        return (
            (
                await connection.execute(
                    sa.select(poll_cursor)
                    .where(poll_cursor.c.bot_id == self.bot_id)
                    .with_for_update()
                )
            )
            .mappings()
            .one()
        )

    @protected(Code.POLL)
    async def offset(self):
        async with self.engine.begin() as connection:
            cursor = await self._cursor(connection)
            if (
                cursor["last_received_at"] is not None
                and self.clock.now() - cursor["last_received_at"]
                > POLL_IDLE_RESET_AFTER
            ):
                # После долгого простоя Telegram может начать с меньшего update_id.
                await connection.execute(
                    processed_update.delete().where(
                        processed_update.c.bot_id == self.bot_id
                    )
                )
                await connection.execute(
                    poll_cursor.update()
                    .where(poll_cursor.c.bot_id == self.bot_id)
                    .values(next_offset=None, last_received_at=None)
                )
                return None
            return cursor["next_offset"]

    @protected(Code.INPUT)
    async def process_update(
        self, payload, *, received_at=None, ingress_monotonic=None, correlation=None
    ):
        update = (
            payload if isinstance(payload, Update) else Update.model_validate(payload)
        )
        received_at = received_at or self.clock.now()
        now = self.clock.now()
        erasing = await self._erasing(update)
        async with self.engine.begin() as connection:
            await mutation_guard(connection, exclusive=erasing)
            cursor = await self._cursor(connection)
            claimed = await connection.scalar(
                insert(processed_update)
                .values(
                    bot_id=self.bot_id,
                    update_id=update.update_id,
                    received_at=received_at,
                    processed_at=now,
                )
                .on_conflict_do_nothing()
                .returning(processed_update.c.update_id)
            )
            if claimed is None:
                owner_id = await connection.scalar(
                    sa.select(processed_update.c.owner_id).where(
                        processed_update.c.bot_id == self.bot_id,
                        processed_update.c.update_id == update.update_id,
                    )
                )
                await write_event(
                    connection,
                    bot_id=self.bot_id,
                    kind="update.duplicate",
                    source="telegram",
                    now=now,
                    owner_id=owner_id,
                    update_id=update.update_id,
                    received_at=received_at,
                    outcome="rejected",
                    reason="duplicate",
                )
                return "duplicate"

            owner_id, response, panel = None, None, None
            work_panels, workout_summary, work_change = [], None, None
            report_diagnostics = {}
            show_menu = False
            reason = "unsupported"
            callback = update.callback_query
            event_kind = "callback.received" if callback else "update.received"
            event_context = {}
            message = callback.message if callback else update.message
            sender = (
                callback.from_user
                if callback
                else (message.from_user if message else None)
            )
            if message and sender and not sender.is_bot:
                if message.chat.type != "private":
                    reason = "private_only"
                    response = PRIVATE_ONLY if not callback else None
                elif message.chat.id != sender.id:
                    reason = "identity_mismatch"
                else:
                    owner_id = None
                    unsupported = not callback and message.text is None
                    if not callback and not unsupported:
                        owner_id = await connection.scalar(
                            insert(account)
                            .values(
                                id=uuid4(),
                                telegram_user_id=sender.id,
                                private_chat_id=message.chat.id,
                                created_at=now,
                            )
                            .on_conflict_do_nothing(
                                index_elements=[account.c.telegram_user_id]
                            )
                            .returning(account.c.id)
                        )
                    first = owner_id is not None
                    owner = (
                        (
                            await connection.execute(
                                sa.select(account)
                                .where(
                                    account.c.telegram_user_id == sender.id,
                                )
                                .with_for_update(key_share=not erasing)
                            )
                        )
                        .mappings()
                        .first()
                    )
                    if owner is not None and not unsupported:
                        owner_id = owner["id"]
                        created_dialog = await connection.scalar(
                            insert(dialog)
                            .values(
                                owner_id=owner_id,
                                chat_id=message.chat.id,
                                step="menu",
                            )
                            .on_conflict_do_nothing()
                            .returning(dialog.c.owner_id)
                        )
                        current = (
                            (
                                await connection.execute(
                                    sa.select(dialog)
                                    .where(
                                        dialog.c.owner_id == owner_id,
                                    )
                                    .with_for_update()
                                )
                            )
                            .mappings()
                            .one()
                        )
                        source_state = current["state"]
                        catalogue = Catalogue(
                            connection,
                            owner,
                            source_state,
                            now,
                            bot_username=self.bot_username,
                        )
                        action, action_payload = None, {}
                        valid_callback = not callback
                        try:
                            async with connection.begin_nested():
                                if callback:
                                    key = await resolve(connection, callback, owner_id)
                                    valid_callback = True
                                    action, action_payload = (
                                        key["action"],
                                        key["payload"],
                                    )
                                    event_kind = (
                                        "workout." + key["action"][2:]
                                        if key["action"].startswith("w_")
                                        else (
                                            "reports." + key["action"][2:]
                                            if key["action"].startswith("r_")
                                            else "catalog." + key["action"]
                                        )
                                    )
                                    event_context = {
                                        name: key["payload"][name]
                                        for name in (
                                            "program_id",
                                            "exercise_id",
                                            "slot_id",
                                            "editor_id",
                                            "workout_id",
                                            "set_id",
                                        )
                                        if key["payload"].get(name)
                                    }
                                    reason = await catalogue.execute(
                                        key["action"], key["payload"]
                                    )
                                else:
                                    text = message.text or ""
                                    command = text.partition(" ")[0]
                                    if command in KNOWN_COMMANDS:
                                        text = command
                                    if current["state"].get(
                                        "view"
                                    ) == "input" and not text.startswith("/"):
                                        event_kind = (
                                            "catalog.input." + current["state"]["kind"]
                                        )
                                    if current["state"].get(
                                        "view"
                                    ) == "workout" and not text.startswith("/"):
                                        event_kind = (
                                            "workout.input." + current["state"]["step"]
                                        )
                                    if (
                                        command == "/start"
                                        and message.text.partition(" ")[2].strip()
                                    ):
                                        from gymbot.catalog.sharing import lookup

                                        try:
                                            identifier = await lookup(
                                                connection,
                                                message.text.partition(" ")[2].strip(),
                                            )
                                        except CatalogError:
                                            identifier = None
                                        catalogue.state = (
                                            {
                                                "view": "shared_plan",
                                                "id": identifier,
                                                "back": {"view": "main"},
                                            }
                                            if identifier
                                            else {
                                                "view": "main",
                                                "_notice": (
                                                    "Ссылка недоступна или отозвана."
                                                ),
                                            }
                                        )
                                        reason = (
                                            "sharing.preview" if identifier else "start"
                                        )
                                        event_kind = "sharing.open"
                                    else:
                                        reason = await catalogue.execute(text=text)
                                if (
                                    catalogue.state.get("view") == "reports"
                                    or source_state.get("view") == "reports"
                                ):
                                    if not callback:
                                        event_kind = (
                                            "reports.input"
                                            if source_state.get("step")
                                            in {"note_input", "fact_input"}
                                            and text not in KNOWN_COMMANDS
                                            else "reports.open"
                                        )
                                    elif action == "navigate":
                                        event_kind = "reports.navigate"
                                if catalogue.erase_requested:
                                    if self.erasure_ledger is None:
                                        raise CatalogError(
                                            "Удаление временно недоступно. "
                                            "Попробуйте позже."
                                        )
                                    from gymbot.operations.erasure import erase

                                    await erase(
                                        connection, owner, self.erasure_ledger, now
                                    )
                                    await write_event(
                                        connection,
                                        bot_id=self.bot_id,
                                        kind="account.deleted",
                                        source="telegram",
                                        now=now,
                                        outcome="accepted",
                                        reason="confirmed",
                                    )
                                    await connection.execute(
                                        poll_cursor.update()
                                        .where(poll_cursor.c.bot_id == self.bot_id)
                                        .values(
                                            next_offset=update.update_id + 1,
                                            last_received_at=received_at,
                                        )
                                    )
                                    return "account.deleted"
                                if catalogue.editor_screen(
                                    source_state
                                ) and not catalogue.editor_screen(catalogue.state):
                                    await catalogue.editor.pending()
                                screen = await catalogue.render()
                                work_panels = await catalogue.work.prepared(
                                    source_state
                                )
                                work_change = catalogue.work.repo.changed
                                if catalogue.work.repo.closed:
                                    closed = await catalogue.work.repo.get(
                                        catalogue.work.repo.closed
                                    )
                                    workout_summary = (
                                        closed["id"],
                                        await catalogue.work.summary(
                                            closed, congratulate=True
                                        ),
                                    )
                                report_diagnostics = (
                                    catalogue.work.repo.report_diagnostics
                                )
                                for state, prefix in (
                                    (source_state, "from"),
                                    (catalogue.state, "to"),
                                ):
                                    if state.get("view") in {"workout", "reports"}:
                                        event_context[prefix + "_step"] = state["step"]
                                        for field in (
                                            "workout_id",
                                            "slot_id",
                                            "set_id",
                                            "exercise_id",
                                            "program_id",
                                        ):
                                            if state.get(field):
                                                event_context[prefix + "_" + field] = (
                                                    state[field]
                                                )
                                                event_context.setdefault(
                                                    field, state[field]
                                                )
                                if catalogue.state.get("view") == "reports":
                                    current_report = catalogue.state
                                    if current_report.get("period") in {
                                        "week",
                                        "month",
                                        "year",
                                    }:
                                        event_context["period"] = current_report[
                                            "period"
                                        ]
                                        event_context["period_offset"] = (
                                            current_report.get("offset", 0)
                                        )
                                    for page_field in (
                                        "page",
                                        "slots_page",
                                        "sets_page",
                                    ):
                                        if isinstance(
                                            current_report.get(page_field), int
                                        ):
                                            event_context[page_field] = current_report[
                                                page_field
                                            ]
                                if source_state.get("view") == "reports" and isinstance(
                                    source_state.get("version"), int
                                ):
                                    event_context["expected_revision"] = source_state[
                                        "version"
                                    ]
                                    if reason in {
                                        "reports.note_save",
                                        "reports.note_delete",
                                        "reports.corrected_recomputed",
                                    }:
                                        event_context["result_revision"] = (
                                            source_state["version"] + 1
                                        )
                                context_field = {
                                    "program": "program_id",
                                    "slot": "slot_id",
                                    "exercise": "exercise_id",
                                    "editor": "editor_id",
                                }.get(catalogue.state.get("view"))
                                if context_field and catalogue.state.get("id"):
                                    event_context[context_field] = catalogue.state["id"]
                        except (CatalogError, InputError) as error:
                            reason = "validation" if valid_callback else "stale"
                            catalogue = Catalogue(
                                connection,
                                owner,
                                clear_notices(current["state"]),
                                now,
                                bot_username=self.bot_username,
                            )
                            if isinstance(error, EditorConflict):
                                catalogue.state = {
                                    "view": error.view,
                                    "editor_id": error.editor_id,
                                    "back": catalogue.state["back"]
                                    if catalogue.state.get("view") == error.view
                                    else catalogue.state,
                                }
                            if valid_callback:
                                try:
                                    screen = await catalogue.render()
                                except CatalogError:
                                    catalogue.state = {"view": "main"}
                                    screen = await catalogue.render()
                                catalogue.state["_notice"] = str(error)
                                catalogue.state["text_page"] = 0
                                work_panels = await catalogue.work.prepared(
                                    source_state
                                )
                        event_context.update(
                            navigation_context(
                                source_state,
                                catalogue.state,
                                action,
                                action_payload,
                                reason,
                            )
                        )
                        if valid_callback:
                            if first:
                                catalogue.state["_introduction"] = True
                            panel = await present(
                                connection,
                                owner,
                                screen,
                                finalize=catalogue.finalize,
                                replace=reason
                                in {"start", "reports.chart", "sharing.preview"}
                                or (
                                    reason == "workout.prompt"
                                    and action
                                    in {"w_actions", "w_skip_prompt", "w_add_prompt"}
                                    and callback.data.startswith("v1.w.")
                                ),
                            )
                            response = screen.text
                            show_menu = reason in {"start", "sharing.preview"}
                            await connection.execute(
                                dialog.update()
                                .where(dialog.c.owner_id == owner_id)
                                .values(
                                    state=catalogue.state,
                                    step=catalogue.state.get("view", "main"),
                                    version=current["version"]
                                    + (created_dialog is None),
                                )
                            )
                        await connection.execute(
                            processed_update.update()
                            .where(
                                processed_update.c.bot_id == self.bot_id,
                                processed_update.c.update_id == update.update_id,
                            )
                            .values(owner_id=owner_id)
                        )
                    elif unsupported:
                        owner_id = owner["id"] if owner else None
                        reason = "unsupported_type"
                        event_kind = "update.unsupported"
                        response = (
                            "Отправьте текст. Для очистки описания "
                            "используйте кнопку «Очистить описание»."
                        )
                        if owner_id:
                            source_state = await connection.scalar(
                                sa.select(dialog.c.state).where(
                                    dialog.c.owner_id == owner_id
                                )
                            )
                            event_context = navigation_context(
                                source_state or {}, source_state or {}, None, {}, reason
                            )
                            await connection.execute(
                                processed_update.update()
                                .where(
                                    processed_update.c.bot_id == self.bot_id,
                                    processed_update.c.update_id == update.update_id,
                                )
                                .values(owner_id=owner_id)
                            )
                    else:
                        reason = "stale"

            if work_change:
                await connection.execute(
                    work_timer.update()
                    .where(
                        work_timer.c.workout_id == work_change[0],
                        sa.or_(
                            work_timer.c.bot_id.is_(None),
                            sa.literal(bool(catalogue.work.repo.timer_events)),
                        ),
                    )
                    .values(bot_id=self.bot_id, delivery_epoch=cursor["delivery_epoch"])
                )
            event_id = await write_event(
                connection,
                bot_id=self.bot_id,
                kind=event_kind,
                context=event_context,
                source="telegram",
                now=now,
                owner_id=owner_id,
                update_id=update.update_id,
                received_at=received_at,
                workout_change=work_change,
                outcome="cancelled"
                if reason
                in (
                    "editor.cancelled",
                    "workout.cancelled",
                    "workout.transfer_declined",
                    "reports.cancelled",
                )
                else (
                    "accepted"
                    if owner_id
                    and reason
                    not in (
                        "stale",
                        "validation",
                        "unsupported_type",
                        "workout.actual_busy",
                    )
                    else "rejected"
                ),
                reason=reason,
            )
            if reason == "reports.corrected_recomputed":
                await write_event(
                    connection,
                    bot_id=self.bot_id,
                    kind="records.recomputed",
                    source="telegram",
                    now=now,
                    owner_id=owner_id,
                    update_id=update.update_id,
                    outcome="accepted",
                    reason="effective_facts",
                    context=dict(
                        event_context,
                        record_count=catalogue.work.repo.recomputed_records,
                    ),
                )
            for identifier, count in report_diagnostics.items():
                await write_event(
                    connection,
                    bot_id=self.bot_id,
                    kind="report.negative_interval",
                    source="telegram",
                    now=now,
                    owner_id=owner_id,
                    update_id=update.update_id,
                    outcome="rejected",
                    reason="negative_interval",
                    context=dict(workout_id=str(identifier), count=count),
                )
            if work_change:
                for notice in catalogue.work.repo.timer_events:
                    await write_event(
                        connection,
                        bot_id=self.bot_id,
                        kind="timer." + notice["kind"],
                        source="telegram",
                        now=now,
                        owner_id=owner_id,
                        update_id=update.update_id,
                        received_at=received_at,
                        outcome="accepted",
                        reason=notice["reason"],
                        context={
                            "workout_id": str(work_change[0]),
                            "generation": notice["generation"],
                            "due_at": notice["due_at"],
                            "source_set_id": notice["source_set_id"],
                        },
                    )
            if reason == "reports.chart":
                caption, snapshot = catalogue.reports.chart_job
                await connection.execute(
                    outbox.insert().values(
                        event_id=event_id,
                        bot_id=self.bot_id,
                        chat_id=message.chat.id,
                        semantic_key=f"chart:{event_id}",
                        kind="chart",
                        text=caption,
                        chart_payload=snapshot,
                        available_at=now,
                        delivery_epoch=cursor["delivery_epoch"],
                    )
                )
            if reason in {"reports.export", "catalog.program_export"}:
                if reason == "catalog.program_export":
                    snapshot = catalogue.program_export_job
                    caption = "Сохранённая программа · снимок на момент запроса."
                else:
                    snapshot = catalogue.reports.export_job
                    caption = (
                        f"Результаты · {len(snapshot['rows'])} подходов · "
                        f"{snapshot['zone']}. Снимок на момент запроса."
                    )
                await connection.execute(
                    outbox.insert().values(
                        event_id=event_id,
                        bot_id=self.bot_id,
                        chat_id=message.chat.id,
                        semantic_key=f"export:{event_id}",
                        kind="export",
                        text=caption,
                        export_payload=snapshot,
                        available_at=now,
                        delivery_epoch=cursor["delivery_epoch"],
                    )
                )
            if response is not None:
                await connection.execute(
                    outbox.insert().values(
                        event_id=event_id,
                        bot_id=self.bot_id,
                        chat_id=message.chat.id,
                        semantic_key=f"reply:{event_id}",
                        text=response,
                        menu=show_menu,
                        card_id=panel["id"] if panel else None,
                        card_generation=panel["generation"] if panel else None,
                        keyboard=panel["keyboard"] if panel else None,
                        version=panel["version"] if panel else 1,
                        available_at=now,
                        delivery_epoch=cursor["delivery_epoch"],
                    )
                )
            if work_change:
                await refresh_progress(
                    connection,
                    work_change[0],
                    self.bot_id,
                    message.chat.id,
                    event_id,
                    cursor["delivery_epoch"],
                    now,
                )
            for work_panel in work_panels:
                await connection.execute(
                    outbox.insert().values(
                        event_id=event_id,
                        bot_id=self.bot_id,
                        chat_id=message.chat.id,
                        semantic_key=f"card:{work_panel['id']}:{work_panel['generation']}:{work_panel['version']}",
                        work_card_id=work_panel["id"],
                        kind="card",
                        workout_id=await connection.scalar(
                            sa.select(work_slot.c.workout_id).where(
                                work_slot.c.id == work_panel["slot_id"]
                            )
                        ),
                        card_generation=work_panel["generation"],
                        version=work_panel["version"],
                        text=work_panel["text"],
                        keyboard=work_panel["keyboard"],
                        entities=work_panel["entities"],
                        available_at=now,
                        delivery_epoch=cursor["delivery_epoch"],
                    )
                )
            if workout_summary:
                identifier, summary_text = workout_summary
                from gymbot.reports.delivery import enqueue

                await enqueue(
                    connection,
                    bot_id=self.bot_id,
                    owner_id=owner_id,
                    chat_id=message.chat.id,
                    event_id=event_id,
                    epoch=cursor["delivery_epoch"],
                    now=now,
                    work_id=identifier,
                    text=summary_text,
                )
            if reason == "start" and not callback:
                await chat_cleanup.enqueue(
                    connection,
                    bot_id=self.bot_id,
                    chat_id=message.chat.id,
                    event_id=event_id,
                    epoch=cursor["delivery_epoch"],
                    now=now,
                    historical=True,
                )
            await enqueue_input_cleanup(
                connection,
                message=message,
                callback=callback,
                reason=reason,
                owner_id=owner_id,
                bot_id=self.bot_id,
                event_id=event_id,
                epoch=cursor["delivery_epoch"],
                now=now,
            )
            await connection.execute(
                poll_cursor.update()
                .where(poll_cursor.c.bot_id == self.bot_id)
                .values(
                    next_offset=max(cursor["next_offset"] or 0, update.update_id + 1),
                    last_received_at=received_at,
                )
            )
        emit(Code.INPUT, Outcome.OK)
        return reason

    async def _erasing(self, update):
        callback = update.callback_query
        if (
            callback is None
            or callback.message is None
            or not (callback.data or "").startswith("v1.p.")
            or callback.message.chat.type != "private"
            or callback.message.chat.id != callback.from_user.id
        ):
            return False
        # Отдельная завершённая read-транзакция: ни одного lock до exclusive guard.
        # Классификация не даёт разрешения: resolve повторно проверит привязку/версию.
        async with self.engine.connect() as c:
            return bool(
                await c.scalar(
                    sa.select(action_key.c.token)
                    .join(account, account.c.id == action_key.c.owner_id)
                    .where(
                        action_key.c.token == callback.data,
                        action_key.c.action == "delete_account_confirm",
                        account.c.telegram_user_id == callback.from_user.id,
                    )
                )
            )
