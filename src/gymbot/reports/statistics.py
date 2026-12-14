"""Календарные сводки, упражнения и рекорды."""

from gymbot.reports.metrics import (
    aggregate,
    duration,
    measure,
    number,
    period,
    records,
    totals,
)
from gymbot.reports.presentation import achievement_text, date
from gymbot.reports.ui import ScreenTools, link
from gymbot.telegram.catalog_ui import Screen, entity_link, home_link, nav


class StatisticsViews(ScreenTools):
    def __init__(self, repo, current):
        self.repo, self.state = repo, current

    async def render(self):
        s, repo = self.state, self.repo
        entries = await repo.entries()
        achievements = records(entries)
        start, end = period(
            repo.now, repo.owner["zone"], s.get("period") or "month", s.get("offset", 0)
        )
        selected = [e for e in entries if start <= e[0]["started_at"] < end]
        heading = (
            f"Период: {date(start, repo.owner['zone'])} "
            f"— {date(end, repo.owner['zone'])} (до "
            f"конца не включая). {repo.owner['zone']}"
        )
        back = link(
            "Назад к статистике",
            "stats",
            period=s.get("period") or "month",
            offset=s.get("offset", 0),
        )
        if s["step"] == "stats":
            data = aggregate(selected, achievements)
            lines = [
                heading,
                (
                    f"Завершено {data['workouts']} тренировок "
                    f"за {duration(data['duration_s'])}."
                ),
                "Средняя длительность: "
                + (
                    duration(data["duration_s"] / data["workouts"])
                    if data["workouts"]
                    else "нет данных"
                ),
                (
                    f"По плану выполнено {number(data['planned_done'])} "
                    f"из {number(data['planned_total'])}. "
                    f"Дополнительно — {number(data['extra_done'])}."
                ),
                (
                    f"Выполнение плана — {measure(data['percent'], '%')}. "
                    f"Всего выполнено {number(data['done'])} "
                    f"подходов."
                ),
                (
                    f"Распознано {number(data['repetitions'])} "
                    f"повторений в {number(data['recognized_sets'])} "
                    f"из {number(data['done'])} подходов."
                ),
                (
                    f"Объём с весом — {measure(data['volume_kg'], ' кг')} "
                    f"в {number(data['weighted_sets'])} "
                    f"подходах."
                ),
                f"Личных рекордов — {data['personal_records']}.",
                (
                    f"Прервано: {data['interrupted']}. Без "
                    f"выполненных подходов: {data['empty']}."
                ),
            ]
            return Screen(
                "\n".join(lines),
                self.periods(s)
                + [
                    [
                        nav("По упражнениям", dict(s, step="exercises", page=0)),
                        nav("Рекорды", dict(s, step="records", page=0)),
                    ],
                    [
                        nav(
                            "Экспорт результатов",
                            dict(
                                s,
                                step="export",
                                page=0,
                                export_bounds=[start.isoformat(), end.isoformat()],
                                export_zone=repo.owner["zone"],
                            ),
                        )
                    ],
                    [home_link()],
                ],
            )
        if s["step"] == "records":
            lines = [heading]
            for work, _, _ in selected:
                for item in achievements.get(work["id"], []):
                    lines.append(
                        (
                            f"{date(work['started_at'], repo.owner['zone'])}. "
                            f"{work['program_name']}. "
                        )
                        + achievement_text(item)
                    )
            return self.text_screen(
                "\n".join(lines)
                if len(lines) > 1
                else heading + "\nНовых рекордов нет.",
                [[back]],
            )
        exercises = {
            str(slot["exercise_id"]): slot["name"]
            for w, slots, _ in selected
            if w["status"] == "completed"
            for slot in slots
        }
        if s["step"] == "exercises":
            choices = sorted(exercises.items(), key=lambda e: (e[1], e[0]))
            page = s.get("page", 0)
            rows = [
                [
                    entity_link(
                        name, dict(s, step="exercise", exercise_id=identifier, page=0)
                    )
                ]
                for identifier, name in choices[page * 8 : page * 8 + 8]
            ]
            if page:
                rows.append([nav("←", dict(s, page=page - 1))])
            if (page + 1) * 8 < len(choices):
                rows.append([nav("→", dict(s, page=page + 1))])
            return Screen(heading + "\nУпражнения за период:", rows + [[back]])
        lines = [heading, exercises.get(s["exercise_id"], "Упражнение")]
        weighted, unweighted, full_volumes = [], [], []
        for work, slots, items in selected:
            group = [
                slot for slot in slots if str(slot["exercise_id"]) == s["exercise_id"]
            ]
            if not group or work["status"] != "completed":
                continue
            facts = [
                i
                for i in items
                if i["slot_id"] in {slot["id"] for slot in group}
                and i["status"] == "done"
            ]
            if not facts:
                continue
            data = totals(work, group, facts)
            lines.append(
                (
                    f"{date(work['started_at'], repo.owner['zone'])}. "
                    f"{work['program_name']}: "
                )
                + " / ".join(i["actual_raw"] for i in facts)
                + (
                    f". Повторы {number(data['repetitions'])}; "
                    f"объём {measure(data['volume_kg'], ' кг')}. "
                    f"Охват повторов {data['recognized_sets']} из {data['done']}; "
                    f"с весом {data['weighted_sets']} из {data['done']}."
                )
            )
            weighted.extend(i for i in facts if i["weight"] is not None)
            unweighted.extend(
                i for i in facts if i["reps"] is not None and i["weight"] is None
            )
            if data["weighted_sets"] == data["done"]:
                full_volumes.append(data["volume_kg"])

        if weighted:
            lines.append(
                "Лучший вес: " + number(max(i["weight"] for i in weighted)) + " кг"
            )
            for weight in sorted({i["weight"] for i in weighted}):
                lines.append(
                    f"Лучшие повторы с {number(weight)} кг: "
                    + number(max(i["reps"] for i in weighted if i["weight"] == weight))
                )
        else:
            lines.append("Лучший вес: нет данных")
        if unweighted:
            lines.append(
                "Лучшие повторы без указанного веса: "
                + number(max(i["reps"] for i in unweighted))
            )
        lines.append(
            "Лучший полный объём: "
            + measure(max(full_volumes) if full_volumes else None, " кг")
        )
        return self.text_screen(
            "\n".join(lines),
            [
                [
                    nav(
                        "График",
                        dict(
                            s,
                            step="chart",
                            page=0,
                            start=start.isoformat(),
                            end=end.isoformat(),
                            back=dict(s),
                        ),
                    )
                ],
                [back],
            ],
        )
