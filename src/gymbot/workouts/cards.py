"""Независимые карточки позиций и ключи, связанные с конкретным подходом."""

import json
import secrets
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from gymbot.catalog.repository import CatalogError
from gymbot.storage.schema import work_card, work_key, work_set, work_slot, workout
from gymbot.telegram.catalog_ui import Button, Screen
from gymbot.telegram.text_pages import caption, pages, units


async def resolve(connection, callback, owner_id):
    key = (
        (
            await connection.execute(
                sa.select(work_key).where(
                    work_key.c.token == callback.data, work_key.c.owner_id == owner_id
                )
            )
        )
        .mappings()
        .first()
    )
    if key is None or callback.message is None:
        raise CatalogError("Кнопка недоступна. Откройте /resume.")
    identity = (
        await connection.execute(
            sa.select(work_slot.c.workout_id, work_slot.c.id)
            .join(work_card, work_card.c.slot_id == work_slot.c.id)
            .where(work_card.c.id == key["card_id"], work_card.c.owner_id == owner_id)
        )
    ).first()
    work = (
        (
            await connection.execute(
                sa.select(workout)
                .where(
                    workout.c.id == identity.workout_id, workout.c.owner_id == owner_id
                )
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    slot = (
        (
            await connection.execute(
                sa.select(work_slot)
                .where(
                    work_slot.c.id == identity.id, work_slot.c.workout_id == work["id"]
                )
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    panel = (
        (
            await connection.execute(
                sa.select(work_card)
                .where(
                    work_card.c.id == key["card_id"], work_card.c.owner_id == owner_id
                )
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    if (
        callback.message.chat.type != "private"
        or panel["chat_id"] != callback.message.chat.id
        or panel["message_id"] != callback.message.message_id
        or panel["generation"] != key["generation"]
        or panel["version"] != key["version"]
        or slot["version"] != key["slot_version"]
    ):
        raise CatalogError("Карточка устарела. Откройте /resume.")
    return dict(
        key,
        payload=dict(
            key["payload"],
            workout_id=str(work["id"]),
            slot_id=str(slot["id"]),
            expected_slot=slot["version"],
        ),
    )


async def screen(repo, work, slot, page=None, notice=None):
    total = await repo.c.scalar(
        sa.select(sa.func.count())
        .select_from(work_set)
        .where(work_set.c.slot_id == slot["id"])
    )
    done = await repo.c.scalar(
        sa.select(sa.func.count())
        .select_from(work_set)
        .where(work_set.c.slot_id == slot["id"], work_set.c.status == "done")
    )
    count_slots = await repo.c.scalar(
        sa.select(sa.func.count())
        .select_from(work_slot)
        .where(work_slot.c.workout_id == work["id"])
    )
    page = max(
        0,
        min(
            (slot["next_no"] - 1) // 8 if page is None else page,
            max(0, (total - 1) // 8),
        ),
    )
    items = (
        (
            await repo.c.execute(
                sa.select(work_set)
                .where(work_set.c.slot_id == slot["id"])
                .order_by(work_set.c.position)
                .offset(page * 8)
                .limit(8)
            )
        )
        .mappings()
        .all()
    )
    live = work["status"] == "active"
    playable = (
        live
        and not slot["deferred"]
        and (work["mode"] == "all_at_once" or work["current_slot_id"] == slot["id"])
    )
    lines = [
        caption(slot["name"], 500) if notice else slot["name"],
        notice or slot["description"],
        f"Упражнение {slot['position']} из {count_slots}. "
        f"Выполнено {done} из {total} подходов.",
        slot["description"] if notice else None,
        f"Версия позиции {slot['version']}. "
        + (
            "Отложено"
            if slot["deferred"]
            else ("Тренировка идёт" if live else "Тренировка закрыта")
        ),
    ]
    from gymbot.reports.presentation import previous_text
    from gymbot.reports.repository import ReportsRepository

    previous = await ReportsRepository(repo).previous(work, slot["exercise_id"])
    rows = []
    if previous:
        text = previous_text(previous, repo.owner["zone"])
        preview = text[:600]
        # Полное значение доступно по отдельному запросу, без потери строк.
        lines.append(preview + ("…" if len(text) > len(preview) else ""))
        rows.append(
            [
                Button(
                    "Весь результат",
                    "r_previous",
                    dict(
                        workout_id=str(work["id"]), exercise_id=str(slot["exercise_id"])
                    ),
                )
            ]
        )
    for item in items:
        prefix = (
            "✓ "
            if item["status"] == "done"
            else (
                "Пропуск "
                if item["status"] == "skipped"
                else ("→ " if playable and item["position"] == slot["next_no"] else "")
            )
        )
        value = item["actual_raw"] if item["status"] == "done" else item["plan_raw"]
        label = f"{prefix}{item['position']}. {value}"
        lines.append(label + (" — Дополнительный" if item["origin"] == "extra" else ""))
        rows.append(
            [
                Button(
                    label,
                    "w_credit",
                    {"set_id": str(item["id"])},
                    disabled=not (
                        playable
                        and item["status"] == "waiting"
                        and item["position"] == slot["next_no"]
                    ),
                )
            ]
        )
    pager = []
    if page:
        pager.append(Button("←", "w_card_page", {"page": page - 1}))
    if (page + 1) * 8 < total:
        pager.append(Button("→", "w_card_page", {"page": page + 1}))
    if pager:
        rows.append(pager)
    if live:
        if playable and await repo.next_set(slot):
            rows.append(
                [
                    Button("Другой результат", "w_actual"),
                    Button("Пропустить", "w_skip_prompt"),
                ]
            )
        rows.append(
            [Button("+ Подход", "w_add_prompt"), Button("Ещё действия", "w_actions")]
        )
        if slot["deferred"]:
            rows.append([Button("Вернуться", "w_return")])
        if work["pending_count"] == 1 and playable and await repo.next_set(slot):
            lines.append("Хотите добавить ещё? Нажмите + до последней отметки")
    rows.append([Button("К тренировке", "w_hub")])
    # Длинный текст доступен страницами; курсор зачёта от страницы не зависит.
    content = pages("\n".join(line for line in lines if line))
    if len(content) > 1:
        rows.append([Button(f"Весь текст ({len(content)} стр.)", "w_full_text")])
    return Screen(content[0], rows)


async def full_text(repo, work, slot):
    items = await repo.sets(slot["id"])
    statuses = {"waiting": "Ожидает", "done": "Выполнен", "skipped": "Пропуск"}
    lines = [
        slot["name"],
        slot["description"],
        f"Упражнение {slot['position']}. Версия позиции {slot['version']}.",
    ]
    for item in items:
        lines.append(
            f"{item['position']}. {item['actual_raw'] or item['plan_raw']} — "
            + statuses[item["status"]]
            + (" (Дополнительный)" if item["origin"] == "extra" else "")
        )
    return "\n".join(lines)


def actual_slot(state):
    if (
        state.get("view") == "workout"
        and state.get("step") in {"fact_input", "fact_confirm"}
        and not state.get("correction")
    ):
        return state["slot_id"]
    return None


def actual_screen(slot, state):
    heading = (
        f"{caption(slot['name'], 500)}\n"
        f"Упражнение №{slot['position']}. Подход №{state['number']}."
    )
    lines = []
    rows = []
    target = {"set_id": state["set_id"]}
    if state.get("_notice"):
        lines.append(state["_notice"])
    lines.append(f"План: {state['old']}")
    if state["step"] == "fact_input":
        lines.append("Введите фактический результат, например 12(40кг).")
    else:
        lines.extend([f"Факт: {state['value']}", "Подтвердить результат?"])
        rows.append([Button("Подтвердить", "w_actual_confirm", target)])
    content = pages("\n".join(lines), 4000 - units(heading))
    page = max(0, min(state.get("actual_page", 0), len(content) - 1))
    body = f"{heading}\n{content[page]}"
    if len(content) > 1:
        body += f"\nТекст: {page + 1}/{len(content)}"
        pager = []
        for label, number in (("Текст ←", page - 1), ("Текст →", page + 1)):
            if 0 <= number < len(content):
                pager.append(Button(label, "w_actual_page", dict(target, page=number)))
        rows.append(pager)
    rows.append([Button("Отмена", "w_cancel", target)])
    return Screen(body, rows)


async def prepare(
    repo,
    slot_id,
    *,
    replace=False,
    page=None,
    preserve_actions=False,
    actual=None,
    notice=None,
):
    work_id = await repo.c.scalar(
        sa.select(work_slot.c.workout_id).where(work_slot.c.id == slot_id)
    )
    work = await repo.get(work_id)
    slot = await repo.slot(work, slot_id)
    await repo.c.execute(
        insert(work_card)
        .values(
            id=uuid4(),
            owner_id=repo.owner["id"],
            slot_id=slot_id,
            chat_id=repo.owner["private_chat_id"],
        )
        .on_conflict_do_nothing(index_elements=[work_card.c.slot_id])
    )
    panel = (
        (
            await repo.c.execute(
                sa.select(work_card)
                .where(work_card.c.slot_id == slot_id)
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    existing = []
    if preserve_actions and not replace:
        existing = (
            (
                await repo.c.execute(
                    sa.select(work_key).where(
                        work_key.c.card_id == panel["id"],
                        work_key.c.generation == panel["generation"],
                        work_key.c.version == panel["version"],
                        work_key.c.slot_version == slot["version"],
                    )
                )
            )
            .mappings()
            .all()
        )
        by_token = {key["token"]: key for key in existing}
        if page is None:
            for row in panel["keyboard"].get("inline_keyboard", []):
                for button in row:
                    key = by_token.get(button.get("callback_data"))
                    if key and key["action"] == "w_card_page":
                        page = key["payload"]["page"] + (
                            1 if button["text"] == "←" else -1
                        )
                        break
                if page is not None:
                    break
    reusable = {
        (key["action"], json.dumps(key["payload"], sort_keys=True)): key["token"]
        for key in existing
    }
    generation = panel["generation"] + bool(replace)
    version = panel["version"] + 1
    if actual is not None:
        view = actual_screen(slot, actual)
    else:
        view = await screen(repo, work, slot, page, notice)
    keys = []
    keyboard = {"inline_keyboard": []}
    for row in view.rows:
        buttons = []
        for button in row:
            if button.disabled:
                buttons.append(
                    {
                        "text": caption(button.display_text),
                        "disabled": {},
                        **(
                            {"style": "success"} if button.text.startswith("✓ ") else {}
                        ),
                    }
                )
                continue
            token = reusable.get(
                (button.action, json.dumps(button.payload, sort_keys=True))
            ) or "v1.w." + secrets.token_urlsafe(16)
            keys.append(
                dict(
                    token=token,
                    owner_id=repo.owner["id"],
                    card_id=panel["id"],
                    generation=generation,
                    version=version,
                    slot_version=slot["version"],
                    action=button.action,
                    payload=button.payload,
                )
            )
            buttons.append(
                {
                    "text": caption(button.display_text),
                    "callback_data": token,
                    **({"style": "primary"} if button.text.startswith("→ ") else {}),
                }
            )
        keyboard["inline_keyboard"].append(buttons)
    await repo.c.execute(
        work_key.delete().where(
            work_key.c.card_id == panel["id"],
            work_key.c.token.not_in([key["token"] for key in keys]),
        )
    )
    if keys:
        statement = insert(work_key).values(keys)
        await repo.c.execute(
            statement.on_conflict_do_update(
                index_elements=[work_key.c.token],
                set_=dict(
                    version=version, generation=generation, slot_version=slot["version"]
                ),
                where=sa.and_(
                    work_key.c.card_id == panel["id"],
                    work_key.c.owner_id == repo.owner["id"],
                ),
            )
        )
    entities = [
        dict(
            type="italic",
            offset=0,
            length=min(units(slot["name"]), units(view.text.split("\n")[0])),
        )
    ]
    await repo.c.execute(
        work_card.update()
        .where(work_card.c.id == panel["id"])
        .values(
            generation=generation,
            version=version,
            text=view.text,
            keyboard=keyboard,
            entities=entities,
            **(
                {
                    "message_id": None,
                    "sent_text": None,
                    "sent_entities": None,
                    "sent_version": None,
                }
                if replace
                else {}
            ),
        )
    )
    return dict(
        panel,
        entities=entities,
        message_id=None if replace else panel["message_id"],
        generation=generation,
        version=version,
        text=view.text,
        keyboard=keyboard,
    )
