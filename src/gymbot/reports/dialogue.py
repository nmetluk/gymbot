"""Команды R и сохранённый ввод с проверкой версии перед подтверждением."""

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError
from gymbot.domain import recognize_result, validate_comment
from gymbot.reports.repository import ReportsRepository
from gymbot.reports.ui import state
from gymbot.reports.views import ReportViews
from gymbot.storage.schema import work_set, workout
from gymbot.telegram.button_labels import menu_action
from gymbot.telegram.commands import KNOWN_COMMANDS
from gymbot.workouts.repository import uid


class Reports:
    def __init__(self, parent):
        self.parent = parent
        self.chart_job = None
        self.export_job = None
        self.chart_series = None
        self.repo = ReportsRepository(parent.work.repo)

    @property
    def state(self):
        return self.parent.state

    @state.setter
    def state(self, value):
        self.parent.state = value

    async def execute(self, command, payload, text):
        current = self.state
        free = current.get("view") == "input" or (
            current.get("view") == "workout"
            and current.get("step")
            in {
                "fact_input",
                "add_custom",
                "extra_name",
                "extra_description",
                "extra_sets",
                "copy_input",
            }
        )
        if (
            current.get("view") == "reports"
            and current.get("step") in {"note_input", "fact_input"}
            and text is not None
            and text not in KNOWN_COMMANDS
        ):
            return await self.input(text)
        if (
            current.get("view") == "reports"
            and current.get("step")
            in {
                "note_input",
                "note_confirm",
                "note_delete",
                "fact_input",
                "fact_confirm",
                "fact_skip",
            }
            and (
                text == "/start"
                or (command == "navigate" and payload.get("_navigation") == "back")
            )
        ):
            self.state = (
                {"view": "main"} if text == "/start" else dict(payload["target"])
            )
            return "reports.cancelled"
        if text == "/result" or command == "w_result":
            work = await self.repo.work.one(
                sa.select(workout)
                .where(
                    workout.c.owner_id == self.repo.owner["id"],
                    workout.c.status != "active",
                )
                .order_by(workout.c.started_at.desc(), workout.c.id)
                .limit(1)
            )
            if not work:
                raise CatalogError("Пока нет итогов. История появится после занятия.")
            self.state = state("detail", workout_id=str(work["id"]))
            return "reports.result"
        menu = menu_action(text)
        if not free and menu in {"История тренировок", "Моя статистика"}:
            self.state = state(
                "history" if menu == "История тренировок" else "stats",
                period=None if menu == "История тренировок" else "month",
            )
            return "reports.open"
        if not command or not command.startswith("r_"):
            return None
        if command == "r_export_send":
            from gymbot.reports.export_data import pending, snapshot

            if current.get("view") != "reports" or current.get("step") != "export":
                raise CatalogError("Откройте экспорт из статистики заново.")
            data = await snapshot(self.repo, current, payload.get("fmt"))
            already = await pending(self.repo.c, self.repo.owner["id"], data)
            self.state = dict(
                current,
                export_notice=(
                    "Такой файл уже в очереди. Дождитесь доставки."
                    if already
                    else "Файл поставлен в очередь. Снимок данных зафиксирован сейчас."
                ),
            )
            if already:
                return "reports.export_pending"
            self.export_job = data
            return "reports.export"
        if command == "r_chart_send":
            from gymbot.reports.chart_views import selected_series
            from gymbot.reports.exercise_chart import METRICS, chart_payload
            from gymbot.telegram.text_pages import caption

            if current.get("view") != "reports" or current.get("step") != "chart":
                raise CatalogError("Откройте график упражнения заново.")
            series = await selected_series(self.repo, current)
            metric = payload.get("metric")
            if metric not in series.metrics:
                raise CatalogError(
                    "За выбранный период больше нет данных по показателю."
                )
            label, unit = METRICS[metric]
            self.chart_job = (
                f"{caption(series.name, 180)} · {label} ({unit})",
                chart_payload(series, metric),
            )
            self.chart_series = series
            self.state = dict(
                current, step="chart_values", metric=metric, page=0, back=dict(current)
            )
            return "reports.chart"
        operation = command[2:]
        work_id = payload.get("workout_id") or current.get("workout_id")
        work = await self.repo.work.get(work_id)
        context = dict(
            workout_id=str(work["id"]),
            slot_id=payload.get("slot_id", current.get("slot_id")),
        )
        slot = (
            await self.repo.work.slot(work, context["slot_id"])
            if context["slot_id"]
            else None
        )
        if operation == "result":
            self.state = state("detail", workout_id=str(work["id"]))
        elif operation == "previous":
            self.state = state(
                "previous",
                workout_id=str(work["id"]),
                exercise_id=payload["exercise_id"],
            )
        elif operation == "note":
            note = await self.repo.note(work, context["slot_id"])
            self.state = state(
                "note_input",
                **context,
                version=note["version"] if note else 0,
                old=note["text"] if note else None,
                back=payload.get("back") or state("detail", workout_id=str(work["id"])),
            )
        elif operation in {"note_save", "note_delete"}:
            if current.get("step") != (
                "note_confirm" if operation == "note_save" else "note_delete"
            ) or current.get("workout_id") != str(work["id"]):
                raise CatalogError("Подтверждение заметки закрыто.")
            await self.repo.save_note(
                work,
                current.get("slot_id"),
                current["version"],
                None if operation == "note_delete" else current["value"],
            )
            self.state = current["back"]
        elif operation == "correct":
            if slot is None or work["status"] == "active":
                raise CatalogError("Исправляйте активную тренировку через её карточку.")
            item = await self.repo.work.one(
                sa.select(work_set).where(
                    work_set.c.id == uid(payload["set_id"]),
                    work_set.c.slot_id == slot["id"],
                )
            )
            if not item or item["credited_at"] is None:
                raise CatalogError("Выберите ранее выполненный подход.")
            self.state = state(
                "fact_input",
                **context,
                set_id=str(item["id"]),
                version=item["revision"],
                old=item["actual_raw"] or item["plan_raw"],
                back=state("slot", **context),
            )
        elif operation in {"fact_save", "fact_skip"}:
            if current.get("step") != (
                "fact_confirm" if operation == "fact_save" else "fact_skip"
            ) or current.get("workout_id") != str(work["id"]):
                raise CatalogError("Подтверждение правки закрыто.")
            await self.repo.correct(
                work,
                slot,
                current["set_id"],
                current["version"],
                current.get("value"),
                skip=operation == "fact_skip",
            )
            self.state = current["back"]
            return "reports.corrected_recomputed"
        else:
            raise CatalogError("Действие отчёта недоступно.")
        return "reports." + operation

    async def input(self, text):
        s = self.state
        if s["step"] == "note_input":
            value = validate_comment(text)
            self.state = dict(s, step="note_confirm", value=value)
            return "reports.note_input"
        recognize_result(text)
        self.state = dict(s, step="fact_confirm", value=text.strip())
        return "reports.fact_input"

    async def render(self):
        if self.chart_series is not None and self.state.get("step") == "chart_values":
            from gymbot.reports.chart_views import render_chart

            return await render_chart(self.repo, self.state, self.chart_series)
        return await ReportViews(self.repo, self.state).render()
