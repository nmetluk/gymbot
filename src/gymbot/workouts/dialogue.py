"""Пользовательские действия W, сохранённый ввод и подтверждения."""

import sqlalchemy as sa

from gymbot.catalog.repository import CatalogError
from gymbot.domain import Field, preview_sets, recognize_result, validate_field
from gymbot.storage.schema import (
    exercise,
    plan_set,
    plan_slot,
    program,
    work_card,
    work_set,
    work_slot,
)
from gymbot.telegram.button_labels import menu_action
from gymbot.telegram.text_pages import caption
from gymbot.workouts import cards, transfer
from gymbot.workouts.repository import Workouts, uid
from gymbot.workouts.views import MODES, WorkoutViews, button


class WorkoutDialogue:
    def __init__(self, catalogue, now):
        self.parent = catalogue
        self.repo = Workouts(catalogue.connection, catalogue.owner, now)
        self.replacements = set()
        self.card_pages = {}
        self.card_notices = {}

    @property
    def state(self):
        return self.parent.state

    @state.setter
    def state(self, value):
        self.parent.state = value

    def view(self, step, **data):
        self.state = dict(view="workout", step=step, **data)

    async def augment(self, screen):
        active = await self.repo.active()
        if active:
            screen.rows.insert(
                0,
                [
                    button("Продолжить тренировку", "resume"),
                    button(
                        "Прервать", "interrupt_prompt", workout_id=str(active["id"])
                    ),
                ],
            )
        else:
            last = await self.repo.last()
            if last:
                plan = await self.repo.one(
                    sa.select(program).where(
                        program.c.id == last["program_id"],
                        program.c.owner_id == self.repo.owner["id"],
                        ~program.c.deleted,
                    )
                )
                has_sets = sa.exists(
                    sa.select(plan_set.c.id).where(plan_set.c.slot_id == plan_slot.c.id)
                )
                valid = plan and await self.repo.c.scalar(
                    sa.select(sa.func.count())
                    .select_from(plan_slot)
                    .where(plan_slot.c.program_id == plan["id"])
                )
                invalid = plan and await self.repo.c.scalar(
                    sa.select(sa.func.count())
                    .select_from(plan_slot)
                    .where(plan_slot.c.program_id == plan["id"], ~has_sets)
                )
                if valid and not invalid:
                    screen.rows.insert(
                        0,
                        [
                            button(
                                f"Повторить: {plan['name']} — {MODES[last['mode']]}",
                                "repeat",
                                workout_id=str(last["id"]),
                            )
                        ],
                    )
        return screen

    async def execute(self, action, data, text):
        accepts_text = self.state.get("view") == "input" or (
            self.state.get("view") == "workout"
            and self.state.get("step")
            in {
                "fact_input",
                "add_custom",
                "extra_name",
                "extra_description",
                "extra_sets",
                "copy_input",
            }
        )
        menu = menu_action(text)
        if text == "/resume" or (
            text == "Продолжить"
            and not accepts_text
            and self.state.get("view") == "workout"
        ):
            action = "w_resume"
        elif text == "/result":
            action = "w_result"
        elif (
            action == "train"
            or text == "/train"
            or (menu == "Начать тренировку" and not accepts_text)
        ):
            active = await self.repo.active()
            if not active:
                return None
            self.view("hub", workout_id=str(active["id"]))
            return "workout.active"
        elif action == "start_program":
            action = "w_choose_mode"
        elif (
            text is not None
            and self.state.get("view") == "workout"
            and not text.startswith("/")
        ):
            if accepts_text:
                return await self.input(text)
            if menu in {
                "Мои программы",
                "Мои упражнения",
                "Настройки",
                "История тренировок",
                "Моя статистика",
            }:
                return None
            raise CatalogError("Выберите действие кнопкой. Для меню отправьте /start.")
        if not action or not action.startswith("w_"):
            return None
        operation = action.removeprefix("w_")
        if operation == "choose_mode":
            active = await self.repo.active()
            if active:
                self.view("hub", workout_id=str(active["id"]))
            else:
                plan = await self.repo.catalog.get(program, data["program_id"])
                program_card = self.state
                self.view("mode", program_id=str(plan["id"]), version=plan["version"])
                if program_card.get("back", {}).get("train_picker"):
                    self.state["back"] = program_card
            return "workout.mode"
        if operation == "repeat":
            last = await self.repo.get(data["workout_id"])
            if await self.repo.active():
                return await self.execute("w_resume", {}, None)
            plan = await self.repo.catalog.get(program, last["program_id"])
            if plan["version"] != last["program_version"]:
                self.view(
                    "mode",
                    program_id=str(plan["id"]),
                    version=plan["version"],
                    changed=True,
                    previous_workout=str(last["id"]),
                )
            else:
                work = await self.repo.start(plan["id"], plan["version"], last["mode"])
                self.view("hub", workout_id=str(work["id"]))
            return "workout.repeat"
        if operation == "launch":
            active = await self.repo.active()
            if active:
                self.view("hub", workout_id=str(active["id"]))
                return "workout.active"
            plan = await self.repo.catalog.get(program, data["program_id"])
            if plan["version"] != data["version"]:
                back = self.state.get("back")
                self.view(
                    "mode",
                    program_id=str(plan["id"]),
                    version=plan["version"],
                    changed=True,
                )
                if back:
                    self.state["back"] = back
                return "workout.plan_changed"
            work = await self.repo.start(plan["id"], data["version"], data["mode"])
            self.view("hub", workout_id=str(work["id"]))
            return "workout.started"
        if operation == "resume":
            work = await self.repo.active()
            if work is None:
                raise CatalogError("Нет активной тренировки. Выберите программу.")
            for slot in await self.repo.slots(work):
                if await self.repo.next_set(slot) and (
                    work["mode"] == "all_at_once"
                    or slot["id"] == work["current_slot_id"]
                    or slot["deferred"]
                ):
                    if data.get("slot_id") and str(slot["id"]) != data["slot_id"]:
                        continue
                    self.repo.dirty.add(slot["id"])
                    self.replacements.add(slot["id"])
            self.view("hub", workout_id=str(work["id"]))
            return "workout.resumed"
        if operation == "result":
            work = await self.repo.last()
            if not work:
                raise CatalogError("Пока нет тренировок.")
            self.view("hub", workout_id=str(work["id"]))
            return "workout.result"
        work_id = data.get("workout_id") or self.state.get("workout_id")
        work = await self.repo.get(work_id)
        slot = None
        if data.get("slot_id"):
            slot = await self.repo.slot(work, data["slot_id"])
            if "expected_slot" in data and slot["version"] != data["expected_slot"]:
                raise CatalogError("Позиция изменилась. Откройте актуальную карточку.")
        if operation in {"actual_page", "cancel"}:
            if slot is not None and (
                cards.actual_slot(self.state) != str(slot["id"])
                or data.get("set_id") != self.state.get("set_id")
            ):
                raise CatalogError("Ввод уже закрыт.")
            if operation == "actual_page":
                self.state["actual_page"] = data["page"]
                return "workout.view"
            self.view("hub", workout_id=str(work["id"]))
            return "workout.cancelled"
        if operation in ("hub", "text_page"):
            self.view("hub", workout_id=str(work["id"]), page=data.get("page", 0))
            return "workout.view"
        if operation in ("transfer", "toggle", "apply", "copy_input", "leave"):
            if operation == "leave":
                self.state = {"view": "main"}
                return "workout.transfer_declined"
            selected = list(self.state.get("selected", []))
            if operation == "toggle":
                selected.remove(data["change_id"]) if data[
                    "change_id"
                ] in selected else selected.append(data["change_id"])
            if operation == "apply":
                result = await transfer.apply(self.repo, work, selected)
                if result is False:
                    self.view(
                        "conflict",
                        workout_id=str(work["id"]),
                        selected=selected,
                        reason=self.repo.transfer_conflict,
                    )
                else:
                    self.view(
                        "transferred",
                        workout_id=str(work["id"]),
                        program_id=str(result),
                    )
            elif operation == "copy_input":
                self.view("copy_input", workout_id=str(work["id"]), selected=selected)
            else:
                self.view(
                    "transfer",
                    workout_id=str(work["id"]),
                    selected=selected,
                    page=data.get("page", 0),
                )
            return "workout.transfer"
        if operation in ("card_page", "full_text"):
            if slot is None:
                raise CatalogError("Выберите позицию тренировки.")
            if operation == "card_page":
                self.repo.dirty.add(slot["id"])
                self.card_pages[slot["id"]] = data["page"]
                self.view("hub", workout_id=str(work["id"]))
            else:
                self.view(
                    "full_text",
                    workout_id=str(work["id"]),
                    slot_id=str(slot["id"]),
                    expected_slot=slot["version"],
                    content=await cards.full_text(self.repo, work, slot),
                    page=data.get("page", 0),
                )
            return "workout.view"
        if work["status"] != "active":
            raise CatalogError("Тренировка уже закрыта.")
        if operation == "stop_timer":
            await self.repo.stop_timer(work)
            self.view("hub", workout_id=str(work["id"]))
        elif operation == "interrupt_prompt":
            self.view("interrupt", workout_id=str(work["id"]))
        elif operation == "interrupt":
            await self.repo.finish(work, "interrupted")
            self.view("hub", workout_id=str(work["id"]))
        elif operation == "extra_exercise":
            self.view(
                "extra_picker", workout_id=str(work["id"]), page=data.get("page", 0)
            )
        elif operation == "extra_create":
            self.view("extra_name", workout_id=str(work["id"]))
        elif operation == "extra_select":
            entry = await self.repo.catalog.get(exercise, data["exercise_id"])
            self.view(
                "extra_sets", workout_id=str(work["id"]), exercise_id=str(entry["id"])
            )
        elif operation == "extra_skip_description":
            return await self.input("")
        elif operation == "extra_confirm":
            if self.state.get("step") != "extra_preview":
                raise CatalogError("Ввод уже закрыт.")
            await self.repo.add_exercise(
                work, self.state["exercise_id"], self.state["values"]
            )
            self.view("hub", workout_id=str(work["id"]))
        elif operation == "resume_slot":
            return await self.execute("w_resume", data, None)
        else:
            if slot is None:
                raise CatalogError("Выберите позицию тренировки.")
            context = dict(
                workout_id=str(work["id"]),
                slot_id=str(slot["id"]),
                expected_slot=slot["version"],
            )
            if operation == "credit":
                if cards.actual_slot(self.state) == str(slot["id"]):
                    # На сообщении 0.7.19 плановая кнопка могла пережить начало ввода.
                    raise CatalogError(
                        "Сначала завершите или отмените ввод результата."
                    )
                await self.repo.credit(work, slot, data["set_id"])
            elif operation == "skip":
                await self.repo.credit(work, slot, data["set_id"], skip=True)
            elif operation == "skip_all":
                await self.repo.skip_remaining(work, slot)
            elif operation == "defer":
                await self.repo.defer(work, slot)
            elif operation == "return":
                await self.repo.return_slot(work, slot)
            elif operation == "undo":
                await self.repo.undo(work, slot)
            elif operation == "actual_confirm":
                if (
                    self.state.get("step") != "fact_confirm"
                    or self.state.get("slot_id") != str(slot["id"])
                    or self.state.get("set_id") != data.get("set_id")
                    or self.state.get("expected_slot") != slot["version"]
                ):
                    raise CatalogError("Подтверждение закрыто.")
                value = self.state["value"]
                if self.state.get("correction"):
                    await self.repo.correct(work, slot, self.state["set_id"], value)
                else:
                    await self.repo.credit(work, slot, self.state["set_id"], value)
                    self.card_notices[slot["id"]] = (
                        f"Сохранено, подход №{self.state['number']}: "
                        f"{caption(value, 180)}"
                    )
            elif operation == "add_repeat":
                items = await self.repo.sets(slot["id"])
                await self.repo.add_set(
                    work, slot, items[-1]["actual_raw"] or items[-1]["plan_raw"]
                )
            elif operation in (
                "actions",
                "add_prompt",
                "add_custom",
                "correct_picker",
                "skip_all_prompt",
            ):
                self.view(operation, **context, page=data.get("page", 0))
                return "workout.prompt"
            elif operation in ("actual", "skip_prompt", "correct"):
                if operation == "actual" and cards.actual_slot(self.state):
                    if cards.actual_slot(self.state) == str(slot["id"]):
                        return "workout.prompt"
                    source = await self.repo.slot(work, self.state["slot_id"])
                    self.state["actual_blocked_slot"] = str(slot["id"])
                    self.card_notices[slot["id"]] = (
                        f"Открыт ввод у упражнения №{source['position']} "
                        f"«{caption(source['name'])}». Завершите или отмените его там."
                    )
                    return "workout.actual_busy"
                if operation == "correct":
                    item = await self.repo.one(
                        sa.select(work_set).where(
                            work_set.c.id == uid(data["set_id"]),
                            work_set.c.slot_id == slot["id"],
                            work_set.c.status == "done",
                        )
                    )
                else:
                    self.repo.playable(work, slot)
                    item = await self.repo.next_set(slot)
                if not item:
                    raise CatalogError("Подход недоступен.")
                self.view(
                    "skip_prompt" if operation == "skip_prompt" else "fact_input",
                    **context,
                    set_id=str(item["id"]),
                    number=item["position"],
                    old=item["actual_raw"] or item["plan_raw"],
                    correction=operation == "correct",
                )
                return "workout.prompt"
            else:
                raise CatalogError("Действие недоступно.")
            self.view("hub", workout_id=str(work["id"]))
        if self.repo.closed:
            self.view("finished", workout_id=str(work["id"]))
        return "workout." + operation

    async def input(self, text):
        state = self.state
        work = await self.repo.get(
            state["workout_id"], active=state["step"] != "copy_input"
        )
        step = state["step"]
        if step == "fact_input":
            recognize_result(text)
            self.state = dict(
                state,
                step="fact_confirm",
                actual_page=0,
                value=validate_field(Field.SET, text),
            )
        elif step == "add_custom":
            slot = await self.repo.slot(work, state["slot_id"])
            if slot["version"] != state["expected_slot"]:
                raise CatalogError("Позиция изменилась. Откройте + заново.")
            await self.repo.add_set(work, slot, text)
            self.view("hub", workout_id=str(work["id"]))
        elif step == "extra_name":
            self.state = dict(
                state,
                step="extra_description",
                name=validate_field(Field.EXERCISE, text),
            )
        elif step == "extra_description":
            entry = await self.repo.catalog.create(exercise, state["name"], text)
            self.view(
                "extra_sets", workout_id=str(work["id"]), exercise_id=str(entry["id"])
            )
        elif step == "extra_sets":
            self.state = dict(
                state, step="extra_preview", values=list(preview_sets(text))
            )
        elif step == "copy_input":
            result = await transfer.apply(
                self.repo, work, state["selected"], copy_name=text
            )
            self.view("transferred", workout_id=str(work["id"]), program_id=str(result))
        else:
            raise CatalogError("Сначала выберите действие в карточке.")
        return "workout.input." + step

    async def summary(self, work, congratulate=False):
        return await WorkoutViews(self.repo, self.state).summary(work, congratulate)

    async def render(self):
        return await WorkoutViews(self.repo, self.state).render()

    async def prepared(self, source_state):
        # Открытие, подтверждение, ошибка и выход обновляют тот же work_card.
        active_slot = cards.actual_slot(self.state)
        for identifier in (cards.actual_slot(source_state), active_slot):
            if identifier:
                self.repo.dirty.add(uid(identifier))
        blocked_before = source_state.get("actual_blocked_slot")
        blocked_now = self.state.get("actual_blocked_slot")
        if blocked_before != blocked_now or self.card_notices:
            for identifier in (blocked_before, blocked_now):
                if identifier:
                    self.repo.dirty.add(uid(identifier))
        panels = list(self.repo.report_panels)
        if not self.repo.dirty:
            return panels
        work_id = await self.repo.c.scalar(
            sa.select(work_slot.c.workout_id).where(
                work_slot.c.id == next(iter(self.repo.dirty))
            )
        )
        work = await self.repo.get(work_id)
        shown = set(
            (
                await self.repo.c.execute(
                    sa.select(work_card.c.slot_id).where(
                        work_card.c.slot_id.in_(self.repo.dirty),
                        work_card.c.message_id.is_not(None),
                    )
                )
            ).scalars()
        )
        slots = (
            (
                await self.repo.c.execute(
                    sa.select(work_slot)
                    .where(
                        work_slot.c.workout_id == work_id,
                        work_slot.c.id.in_(self.repo.dirty),
                    )
                    .order_by(work_slot.c.position)
                )
            )
            .mappings()
            .all()
        )
        for slot in slots:
            identifier = slot["id"]
            if work["status"] != "active" and identifier not in shown:
                continue
            if (
                work["mode"] == "sequential"
                and identifier != work["current_slot_id"]
                and identifier not in shown
            ):
                continue
            if identifier in self.repo.dirty:
                panels.append(
                    await cards.prepare(
                        self.repo,
                        identifier,
                        replace=identifier in self.replacements,
                        page=self.card_pages.get(identifier),
                        preserve_actions=str(identifier)
                        in (blocked_before, blocked_now),
                        actual=self.state if str(identifier) == active_slot else None,
                        notice=self.card_notices.get(identifier),
                    )
                )
        return panels
