"""Экраны W: сохраняемый диалог отделён от представлений."""

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError
from gymbot.storage.schema import exercise, program, work_set, work_slot
from gymbot.telegram.catalog_ui import Button, Screen, nav
from gymbot.telegram.text_pages import pages
from gymbot.workouts import transfer

MODES = {"sequential": "Поочерёдно", "all_at_once": "Все сразу"}


def button(label, operation, **payload):
    return Button(label, "w_" + operation, payload)


def rest_label(source, resolved):
    if source is None:
        return f"По умолчанию ({resolved} с)"
    return "Отключён" if source == 0 else f"{source} с"


class WorkoutViews:
    def __init__(self, repo, state):
        self.repo, self.state = repo, state

    async def summary(self, work, congratulate=False):
        slots = await self.repo.slots(work)
        totals = {"done": 0, "skipped": 0, "waiting": 0}
        lines = [f"Тренировка: {work['program_name']} — {MODES[work['mode']]}"]
        for slot in slots:
            lines.append(f"{slot['position']}. {slot['name']}")
            for item in await self.repo.sets(slot["id"]):
                totals[item["status"]] += 1
                value = item["actual_raw"] or item["plan_raw"]
                lines.append(
                    f"  {item['position']}. {value} — "
                    + {"done": "Выполнен", "skipped": "Пропуск", "waiting": "Ожидает"}[
                        item["status"]
                    ]
                    + (" (Дополнительный)" if item["origin"] == "extra" else "")
                )
        heading = (
            "Тренировка прервана"
            if work["status"] == "interrupted"
            else (
                "Тренировка идёт"
                if work["status"] == "active"
                else (
                    "Нет выполненных подходов"
                    if not totals["done"]
                    else (
                        "Тренировка завершена с пропусками"
                        if totals["skipped"]
                        else "Тренировка завершена"
                    )
                )
            )
        )
        if (
            congratulate
            and work["status"] == "completed"
            and totals["done"]
            and not totals["skipped"]
        ):
            heading = "Поздравляем! " + heading
        return "\n".join(
            [
                heading,
                *lines,
                f"Выполнено: {totals['done']}. Пропущено: {totals['skipped']}. "
                f"Осталось: {totals['waiting']}.",
            ]
        )

    async def render(self):
        s = self.state
        step = s["step"]
        if step == "mode":
            plan = await self.repo.catalog.get(program, s["program_id"])
            lines = [f"№{plan['number']}. {plan['name']}. Версия {plan['version']}."]
            if s.get("changed"):
                lines.insert(
                    0,
                    "Программа изменилась после прошлого запуска. "
                    "Проверьте актуальный состав:",
                )
            if s.get("previous_workout"):
                previous = await self.repo.get(s["previous_workout"])
                lines.append(
                    f"Было: версия {previous['program_version']}. "
                    f"Программа: {previous['program_name']}"
                )
                for slot in await self.repo.slots(previous):
                    if slot["origin"] == "plan":
                        items = await self.repo.sets(slot["id"])
                        lines.append(f"Описание: {slot['description']}")
                        lines.append(
                            "Отдых: " + rest_label(slot["source_rest"], slot["rest"])
                        )
                        lines.append(
                            f"{slot['position']}. {slot['name']}: "
                            + " / ".join(
                                item["plan_raw"]
                                for item in items
                                if item["origin"] == "plan"
                            )
                        )
                lines.append(f"Сейчас: версия {plan['version']}")
            for slot in await self.repo.catalog.slots(plan["id"]):
                entry = await self.repo.catalog.get(exercise, slot["exercise_id"])
                lines.append(f"Описание: {entry['description']}")
                lines.append(
                    "Отдых: "
                    + rest_label(
                        slot["rest"],
                        self.repo.owner["rest_seconds"]
                        if slot["rest"] is None
                        else slot["rest"],
                    )
                )
                lines.append(
                    f"{slot['position']}. {entry['name']}: "
                    + " / ".join(
                        i["raw"] for i in await self.repo.catalog.sets(slot["id"])
                    )
                )
            content = pages("\n".join(lines))
            page = min(s.get("page", 0), len(content) - 1)
            rows = [
                [
                    button(
                        label,
                        "launch",
                        program_id=s["program_id"],
                        version=s["version"],
                        mode=mode,
                    )
                ]
                for mode, label in MODES.items()
            ]
            if page:
                rows.append([nav("Текст ←", dict(s, page=page - 1))])
            if page + 1 < len(content):
                rows.append([nav("Текст →", dict(s, page=page + 1))])
            rows.append(
                [
                    nav(
                        "Назад",
                        {
                            "view": "program",
                            "id": s["program_id"],
                            "back": {"view": "programs"},
                        },
                    )
                ]
            )
            return Screen(content[page] + "\nВыберите режим:", rows)
        work = await self.repo.get(s["workout_id"])
        context = dict(workout_id=str(work["id"]))
        back = button("Назад", "cancel", **context)
        if step == "finished":
            return Screen(
                "Тренировка закрыта. Итог — в отдельном сообщении.",
                [
                    [button("Показать результат", "hub", **context)],
                    [
                        button("Оставить как есть", "leave", **context),
                        button("Обновить программу", "transfer", **context),
                    ],
                    [nav("Главное меню", {"view": "main"})],
                ],
            )
        if step == "hub":
            if work["status"] != "active":
                content = pages(await self.summary(work))
                page = min(s.get("page", 0), len(content) - 1)
                rows = [
                    [
                        button("Оставить как есть", "leave", **context),
                        button("Обновить программу", "transfer", **context),
                    ]
                ]
                if page:
                    rows.append([button("←", "text_page", **context, page=page - 1)])
                if page + 1 < len(content):
                    rows.append([button("→", "text_page", **context, page=page + 1)])
                rows.append([nav("Главное меню", {"view": "main"})])
                return Screen(content[page], rows)
            total = await self.repo.c.scalar(
                sa.select(sa.func.count())
                .select_from(work_slot)
                .where(work_slot.c.workout_id == work["id"])
            )
            page = max(0, min(s.get("page", 0), max(0, (total - 1) // 8)))
            slots = (
                (
                    await self.repo.c.execute(
                        sa.select(work_slot)
                        .where(work_slot.c.workout_id == work["id"])
                        .order_by(work_slot.c.position)
                        .offset(page * 8)
                        .limit(8)
                    )
                )
                .mappings()
                .all()
            )
            rows = [[button("Восстановить карточки", "resume", **context)]]
            if page:
                rows.append([button("←", "text_page", **context, page=page - 1)])
            if (page + 1) * 8 < total:
                rows.append([button("→", "text_page", **context, page=page + 1)])
            for slot in slots:
                if slot["deferred"]:
                    rows.append(
                        [
                            button(
                                f"Вернуться: {slot['position']}. {slot['name']}",
                                "return",
                                **context,
                                slot_id=str(slot["id"]),
                                expected_slot=slot["version"],
                            )
                        ]
                    )
                elif work["mode"] == "all_at_once" and await self.repo.next_set(slot):
                    rows.append(
                        [
                            button(
                                f"Карточка {slot['position']}. {slot['name']}",
                                "resume_slot",
                                **context,
                                slot_id=str(slot["id"]),
                            )
                        ]
                    )
                # Закрытая позиция также доступна для дополнения до конца занятия.
                rows.append(
                    [
                        button(
                            f"+ Подход: {slot['position']}. {slot['name']}",
                            "add_prompt",
                            **context,
                            slot_id=str(slot["id"]),
                            expected_slot=slot["version"],
                        )
                    ]
                )
            rows += [
                [button("Остановить таймер", "stop_timer", **context)],
                [button("+ Упражнение", "extra_exercise", **context)],
                [button("Прервать", "interrupt_prompt", **context)],
                [nav("Главное меню", {"view": "main"})],
            ]
            return Screen(
                f"{work['program_name']} — {MODES[work['mode']]}\n"
                f"Тренировка идёт. Осталось {work['pending_count']} подходов.\n"
                + (
                    "Хотите добавить ещё? Нажмите + до последней отметки\n"
                    if work["pending_count"] == 1
                    else ""
                )
                + (
                    "Остались отложенные упражнения. Выберите возврат."
                    if work["mode"] == "sequential" and work["current_slot_id"] is None
                    else "Карточки упражнений — в отдельных сообщениях."
                ),
                rows,
            )
        if step in ("transfer", "conflict", "copy_input", "transferred"):
            selected = s.get("selected", [])
            if step == "conflict":
                return Screen(
                    (
                        "У программы открыт несохранённый черновик. "
                        "Сохраните отдельную программу, "
                        "чтобы оставить черновик доступным."
                        if s.get("reason") == "draft"
                        else "Версия программы изменилась. "
                        "Исходный план не будет перезаписан. "
                        "Сохранить отдельную программу?"
                    ),
                    [
                        [
                            button(
                                "Сохранить отдельную программу", "copy_input", **context
                            )
                        ],
                        [back],
                    ],
                )
            if step == "copy_input":
                return Screen("Название отдельной программы:", [[back]])
            if step == "transferred":
                return Screen(
                    "Выбранные изменения сохранены. Снимок и факты тренировки прежние.",
                    [
                        [
                            nav(
                                "Открыть программу",
                                {
                                    "view": "program",
                                    "id": s["program_id"],
                                    "back": {"view": "programs"},
                                },
                            )
                        ],
                        [back],
                    ],
                )
            changes = await transfer.differences(self.repo, work)
            page = max(0, min(s.get("page", 0), max(0, (len(changes) - 1) // 8)))
            rows = [
                [
                    button(
                        ("✓ " if c["id"] in selected else "□ ") + c["label"],
                        "toggle",
                        **context,
                        change_id=c["id"],
                        page=page,
                    )
                ]
                for c in changes[page * 8 : page * 8 + 8]
            ]
            if page:
                rows.append([button("←", "transfer", **context, page=page - 1)])
            if (page + 1) * 8 < len(changes):
                rows.append([button("→", "transfer", **context, page=page + 1)])
            rows += [[button("Применить выбранное", "apply", **context)], [back]]
            return Screen(
                "Выберите изменения. По умолчанию ничего не переносится.\n"
                + "\n".join(c["label"] for c in changes[page * 8 : page * 8 + 8]),
                rows,
            )
        if step == "interrupt":
            return Screen(
                "Прервать тренировку? Выполненные подходы сохранятся.",
                [
                    [button("Да, прервать", "interrupt", **context)],
                    [button("Нет, продолжить", "cancel", **context)],
                ],
            )
        if step == "extra_picker":
            entries, total, page = await self.repo.catalog.listing(
                exercise, page=s.get("page", 0)
            )
            rows = [
                [
                    button(
                        f"№{e['number']}. {e['name']}",
                        "extra_select",
                        **context,
                        exercise_id=str(e["id"]),
                    )
                ]
                for e in entries
            ]
            if page:
                rows.append([button("←", "extra_exercise", **context, page=page - 1)])
            if (page + 1) * 8 < total:
                rows.append([button("→", "extra_exercise", **context, page=page + 1)])
            return Screen(
                "Дополнительное упражнение: выберите или создайте.",
                rows + [[button("Создать новое", "extra_create", **context)], [back]],
            )
        if step in ("extra_name", "extra_description", "extra_sets", "extra_preview"):
            prompt = {
                "extra_name": "Название упражнения:",
                "extra_description": "Описание упражнения:",
                "extra_sets": "Введите подходы: числа через пробел или по строкам.",
                "extra_preview": "Добавить дополнительные подходы?\n"
                + " / ".join(s.get("values", [])),
            }[step]
            rows = []
            if step == "extra_description":
                rows.append([button("Пропустить", "extra_skip_description", **context)])
            if step == "extra_preview":
                rows.append([button("Добавить упражнение", "extra_confirm", **context)])
            return Screen(prompt, rows + [[back]])
        slot = await self.repo.slot(work, s["slot_id"])
        context.update(slot_id=str(slot["id"]), expected_slot=s["expected_slot"])
        if step == "actions":
            return Screen(
                f"{slot['position']}. {slot['name']}: действия",
                [
                    [
                        button(
                            "Остановить таймер",
                            "stop_timer",
                            workout_id=str(work["id"]),
                        )
                    ],
                    [
                        button("Исправить значение", "correct_picker", **context),
                        button("Снять отметку", "undo", **context),
                    ],
                    [
                        button("Пропустить упражнение", "skip_all_prompt", **context),
                        button("Отложить", "defer", **context),
                    ],
                    [
                        button(
                            "+ Упражнение", "extra_exercise", workout_id=str(work["id"])
                        )
                    ],
                    [back],
                ],
            )
        if step == "correct_picker":
            items = [
                i for i in await self.repo.sets(slot["id"]) if i["status"] == "done"
            ]
            page = max(0, min(s.get("page", 0), max(0, (len(items) - 1) // 8)))
            rows = [
                [
                    button(
                        f"{i['position']}. {i['actual_raw']}",
                        "correct",
                        **context,
                        set_id=str(i["id"]),
                    )
                ]
                for i in items[page * 8 : page * 8 + 8]
            ]
            if page:
                rows.append([button("←", "correct_picker", **context, page=page - 1)])
            if (page + 1) * 8 < len(items):
                rows.append([button("→", "correct_picker", **context, page=page + 1)])
            return Screen("Выберите выполненный подход по номеру.", rows + [[back]])
        if step == "skip_prompt":
            return Screen(
                f"Пропустить подход №{s['number']} ({s['old']})?",
                [
                    [button("Да, пропустить", "skip", **context, set_id=s["set_id"])],
                    [back],
                ],
            )
        if step == "skip_all_prompt":
            count = await self.repo.c.scalar(
                sa.select(sa.func.count())
                .select_from(work_set)
                .where(work_set.c.slot_id == slot["id"], work_set.c.status == "waiting")
            )
            return Screen(
                f"Пропустить оставшиеся подходы: {count}? Выполненные сохранятся.",
                [[button("Да, пропустить остаток", "skip_all", **context)], [back]],
            )
        if step == "fact_input":
            return Screen(
                f"Подход №{s['number']}. "
                + ("Прежний факт: " if s["correction"] else "План: ")
                + s["old"]
                + "\nВведите новое значение:",
                [[back]],
            )
        if step == "fact_confirm":
            return Screen(
                f"Подход №{s['number']}: {s['old']} → {s['value']}\nПодтвердить?",
                [
                    [
                        button(
                            "Подтвердить",
                            "actual_confirm",
                            **context,
                            set_id=s["set_id"],
                        )
                    ],
                    [back],
                ],
            )
        if step == "add_prompt":
            return Screen(
                "Дополнительный подход в конец упражнения:",
                [
                    [button("Повторить последнее", "add_repeat", **context)],
                    [button("Своё значение", "add_custom", **context)],
                    [back],
                ],
            )
        if step == "add_custom":
            return Screen("Введите значение дополнительного подхода:", [[back]])
        if step == "full_text":
            content = pages(s["content"])
            page = min(s.get("page", 0), len(content) - 1)
            rows = []
            if page:
                rows.append([nav("Текст ←", dict(s, page=page - 1))])
            if page + 1 < len(content):
                rows.append([nav("Текст →", dict(s, page=page + 1))])
            return Screen(content[page], rows + [[back]])
        raise CatalogError("Откройте /resume.")
