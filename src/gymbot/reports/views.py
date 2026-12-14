"""Экраны R: читаемые снимки, страницы и календарная аналитика."""

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError
from gymbot.reports.metrics import (
    duration,
)
from gymbot.reports.presentation import (
    SET_STATUS,
    STATUS,
    date,
    previous_text,
    summary,
)
from gymbot.reports.statistics import StatisticsViews
from gymbot.reports.ui import ScreenTools, action, link, state
from gymbot.storage.schema import workout
from gymbot.telegram.catalog_ui import Button, Screen, entity_link, home_link, nav
from gymbot.workouts.repository import uid


class ReportViews(ScreenTools):
    def __init__(self, repo, current):
        self.repo, self.state = repo, current

    async def render(self):
        s, repo = self.state, self.repo
        step = s["step"]
        main = home_link()
        if step == "history":
            entries, has_more = await repo.listing(s)
            lines = ["История тренировок — " + repo.owner["zone"]]
            rows = []
            for work in entries:
                label = (
                    f"{date(work['started_at'], repo.owner['zone'])} "
                    f"— {work['program_name']}"
                )
                status = (
                    "Нет выполненных подходов"
                    if work["status"] == "completed" and not work["done_count"]
                    else STATUS[work["status"]]
                )
                lines.append(
                    label
                    + (
                        f". {status}. "
                        + duration(
                            (work["ended_at"] - work["started_at"]).total_seconds()
                        )
                        + ". "
                        + f"Выполнено: {work['done_count']}."
                    )
                )
                rows.append(
                    [link(label, "detail", workout_id=str(work["id"]), back=dict(s))]
                )
            if not entries:
                lines.append("Нет занятий за выбранный период.")
            trail = s.get("trail", [])
            if trail:
                rows.append([nav("←", dict(s, cursor=trail[-1], trail=trail[:-1]))])
            if has_more:
                last = entries[-1]
                cursor = [last["started_at"].isoformat(), str(last["id"])]
                rows.append(
                    [nav("→", dict(s, cursor=cursor, trail=trail + [s.get("cursor")]))]
                )
            rows += self.periods(s)
            rows += [
                [link("Фильтр программы", "programs", back=dict(s))],
                [
                    nav(
                        "Все периоды",
                        dict(
                            s, period=None, page=0, anchor=None, cursor=None, trail=[]
                        ),
                    ),
                    nav(
                        "Все программы",
                        dict(
                            s,
                            program_id=None,
                            page=0,
                            anchor=None,
                            cursor=None,
                            trail=[],
                        ),
                    ),
                ],
                [main],
            ]
            return Screen("\n".join(lines), rows)
        if step == "programs":
            query = (
                sa.select(workout.c.program_id, workout.c.program_name)
                .where(
                    workout.c.owner_id == repo.owner["id"], workout.c.status != "active"
                )
                .distinct(workout.c.program_id)
                .order_by(workout.c.program_id, workout.c.started_at.desc())
            )
            # Выбор фильтра страницами, включая удалённые программы по снимку.
            entries = (
                await repo.c.execute(query.offset(s.get("page", 0) * 8).limit(9))
            ).all()
            rows = [
                [
                    entity_link(
                        name,
                        dict(
                            s["back"],
                            program_id=str(identifier),
                            page=0,
                            anchor=None,
                            cursor=None,
                            trail=[],
                        ),
                    )
                ]
                for identifier, name in entries[:8]
            ]
            if s.get("page", 0):
                rows.append([nav("←", dict(s, page=s["page"] - 1))])
            if len(entries) > 8:
                rows.append([nav("→", dict(s, page=s.get("page", 0) + 1))])
            return Screen(
                "Программа в истории (название из снимка):",
                rows + [[nav("Назад", s["back"])]],
            )
        if step == "export":
            from gymbot.reports.export_data import export_screen

            return export_screen(repo, s)
        if step in {"chart", "chart_values"}:
            from gymbot.reports.chart_views import render_chart

            return await render_chart(repo, s)
        if step in {"stats", "exercises", "exercise", "records"}:
            return await StatisticsViews(self.repo, self.state).render()
        work = await repo.work.get(s["workout_id"])
        context = dict(workout_id=str(work["id"]))
        if step == "detail":
            slots = await repo.work.slots(work)
            rows = [
                [
                    link(
                        f"{slot['position']}. {slot['name']}",
                        "slot",
                        **context,
                        slot_id=str(slot["id"]),
                        back=dict(s),
                    )
                ]
                for slot in slots
            ]
            rows = rows[s.get("slots_page", 0) * 8 : s.get("slots_page", 0) * 8 + 8]
            if s.get("slots_page", 0):
                rows.append([nav("Позиции ←", dict(s, slots_page=s["slots_page"] - 1))])
            if (s.get("slots_page", 0) + 1) * 8 < len(slots):
                rows.append(
                    [nav("Позиции →", dict(s, slots_page=s.get("slots_page", 0) + 1))]
                )
            rows += [
                [Button("Обновить программу", "w_transfer", context)],
                [action("Комментарий к тренировке", "note", **context, back=dict(s))],
                [nav("Назад", s.get("back", state("history")))],
                [main],
            ]
            return self.text_screen(await summary(repo, work), rows)
        if step == "previous":
            return self.text_screen(
                previous_text(
                    await repo.previous(work, uid(s["exercise_id"])), repo.owner["zone"]
                ),
                [[nav("Назад", dict(view="workout", step="hub", **context))], [main]],
            )
        slot = await repo.work.slot(work, s["slot_id"]) if s.get("slot_id") else None
        if step == "slot":
            items = await repo.work.sets(slot["id"])
            lines = [slot["name"], slot["description"]]
            for item in items:
                lines.append(
                    f"{item['position']}. План {item['plan_raw']}; "
                    f"факт {item['actual_raw'] or '—'}; {SET_STATUS[item['status']]}; "
                    f"версия {item['revision']}"
                    + (
                        ". Дополнительный"
                        if item["origin"] == "extra"
                        else ". Исходный"
                    )
                )
                if item["credited_at"] is not None:
                    lines.append(
                        "Первичный зачёт: "
                        + date(item["credited_at"], repo.owner["zone"], precise=True)
                    )
            for revision in await repo.revisions(slot):
                if revision["previous_revision"]:
                    lines.append(
                        f"Правка №{revision['position']}, версия "
                        f"{revision['revision']}, "
                        + date(revision["changed_at"], repo.owner["zone"], precise=True)
                        + ": "
                        + f"{revision['before']['actual_raw'] or 'Пропуск'} "
                        f"→ {revision['after']['actual_raw'] or 'Пропуск'}"
                    )
            rows = [
                [
                    action(
                        f"Исправить №{i['position']}",
                        "correct",
                        **context,
                        slot_id=str(slot["id"]),
                        set_id=str(i["id"]),
                    )
                ]
                for i in items
                if i["credited_at"] is not None and work["status"] != "active"
            ]
            # Выбор подхода тоже ограничен восьмью кнопками.
            start = s.get("sets_page", 0) * 8
            count = len(rows)
            rows = rows[start : start + 8]
            if start:
                rows.append([nav("Подходы ←", dict(s, sets_page=s["sets_page"] - 1))])
            if start + 8 < count:
                rows.append(
                    [nav("Подходы →", dict(s, sets_page=s.get("sets_page", 0) + 1))]
                )
            note = await repo.note(work, str(slot["id"]))
            if note and note["text"] is not None:
                lines.append("Комментарий: " + note["text"])
            rows += [
                [
                    action(
                        "Комментарий к упражнению",
                        "note",
                        **context,
                        slot_id=str(slot["id"]),
                        back=dict(s),
                    )
                ],
                [nav("Назад", s.get("back", state("detail", **context)))],
            ]
            return self.text_screen("\n".join(lines), rows)
        back = nav("Назад", s.get("back", state("detail", **context)))
        if step == "note_input":
            rows = (
                [[nav("Удалить комментарий", dict(s, step="note_delete"))]]
                if s.get("old")
                else []
            )
            return self.text_screen(
                "Заметка: "
                + (s.get("old") or "нет")
                + "\nВведите непустой комментарий (1–500):",
                rows + [[back]],
            )
        if step == "note_confirm":
            return self.text_screen(
                "Сохранить комментарий?\n" + s["value"],
                [[action("Сохранить комментарий", "note_save", **context)], [back]],
            )
        if step == "note_delete":
            return Screen(
                "Удалить комментарий?",
                [[action("Да, удалить комментарий", "note_delete", **context)], [back]],
            )
        if step == "fact_input":
            return Screen(
                (
                    f"Прежний факт: {s['old']}. Версия {s['version']}.\nВведите "
                    f"новое значение:"
                ),
                [[nav("Пометить пропущенным", dict(s, step="fact_skip"))], [back]],
            )
        if step == "fact_confirm":
            return Screen(
                f"Факт: {s['old']} → {s['value']}. Подтвердить?",
                [
                    [
                        action(
                            "Подтвердить правку",
                            "fact_save",
                            **context,
                            slot_id=s["slot_id"],
                        )
                    ],
                    [back],
                ],
            )
        if step == "fact_skip":
            return Screen(
                "Пометить ошибочно зачтённый подход пропущенным?",
                [
                    [
                        action(
                            "Да, пометить пропущенным",
                            "fact_skip",
                            **context,
                            slot_id=s["slot_id"],
                        )
                    ],
                    [back],
                ],
            )
        raise CatalogError("Откройте историю заново.")
