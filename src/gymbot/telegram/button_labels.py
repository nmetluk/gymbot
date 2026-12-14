"""Подписи стандартных действий. Данные и маршруты хранятся отдельно."""

MENU_ICONS = {
    "Начать тренировку": "🏋️",
    "Мои программы": "📋",
    "Мои упражнения": "💪",
    "История тренировок": "🗓️",
    "Моя статистика": "📊",
    "Настройки": "⚙️",
}
REPLY_LABELS = {f"{icon} {name}": name for name, icon in MENU_ICONS.items()}

# Имена этих переходов задаёт интерфейс. Строки каталога с произвольным
# пользовательским именем оформляются отдельной ссылкой на объект.
NAV_ICONS = {
    **MENU_ICONS,
    "Назад": "⬅️",
    "Нет, назад": "⬅️",
    "Назад по тексту": "⬅️",
    "Назад к статистике": "⬅️",
    "Назад по периоду": "⬅️",
    "Вперёд": "➡️",
    "Далее": "➡️",
    "Сейчас": "📅",
    "Поиск": "🔍",
    "Фильтр программы": "🔍",
    "Все программы": "📋",
    "Все периоды": "📅",
    "Неделя": "📅",
    "Месяц": "📅",
    "Год": "📅",
    "График": "📈",
    "По упражнениям": "💪",
    "Рекорды": "🏆",
    "Архив": "🗄️",
    "Действующие": "📂",
    "Создать": "➕",
    "Создать новое": "➕",
    "Добавить упражнение": "➕",
    "Выбрать из моих упражнений": "💪",
    "Открыть программу": "📋",
    "Редактировать подходы": "✏️",
    "Продолжить черновик": "▶️",
    "Отменить правки": "↩️",
    "Переименовать": "✏️",
    "Название": "✏️",
    "Описание": "📝",
    "Изменить во всех планах": "✏️",
    "Выгрузить программу": "📥",
    "Копировать программу": "📋",
    "Копировать в программу": "📋",
    "Переместить по номеру": "↕️",
    "Удалить программу": "🗑️",
    "Удалить позицию": "🗑️",
    "Удалить мои данные": "🗑️",
    "Удалить комментарий": "🗑️",
    "Пометить пропущенным": "⏭️",
    "Своё значение": "✏️",
    "Продолжить список": "📋",
    "Вставить список": "📋",
    "Изменить подход": "✏️",
    "Заменить": "✏️",
    "Вставить до": "➕",
    "Вставить после": "➕",
    "Переместить": "↕️",
    "Общий отдых": "⏱️",
    "Другое число секунд": "⏱️",
    "Часовой пояс IANA": "🌐",
}

ACTION_ICONS = {
    "train": MENU_ICONS["Начать тренировку"],
    "start_program": MENU_ICONS["Начать тренировку"],
    "save": "💾",
    "save_confirmed": "💾",
    "repeat": "🔁",
    "pop": "↩️",
    "set_copy": "📋",
    "set_delete": "🗑️",
    "continue_selection": "▶️",
    "replace_selection": "🔄",
    "discard_preview": "↩️",
    "append_preview": "➕",
    "separate": "📋",
    "skip_description": "⏭️",
    "clear_description": "🧹",
    "delete_account_confirm": "🗑️",
    "delete_program": "🗑️",
    "delete_slot": "🗑️",
    "cancel_editor": "↩️",
    "rest": "⏱️",
    "w_cancel": "⬅️",
    "w_actual": "✏️",
    "w_actual_confirm": "✅",
    "w_skip_prompt": "⏭️",
    "w_skip": "⏭️",
    "w_skip_all": "⏭️",
    "w_skip_all_prompt": "⏭️",
    "w_defer": "⏸️",
    "w_return": "▶️",
    "w_add_prompt": "➕",
    "w_add_repeat": "🔁",
    "w_add_custom": "✏️",
    "w_actions": "⚙️",
    "w_resume": "▶️",
    "w_resume_slot": "📄",
    "w_repeat": "🔁",
    "w_stop_timer": "⏱️",
    "w_hub": "🏋️",
    "w_full_text": "📄",
    "w_interrupt_prompt": "⏹️",
    "w_interrupt": "⏹️",
    "w_transfer": "🔄",
    "w_copy_input": "💾",
    "w_leave": "✅",
    "w_apply": "✅",
    "w_correct_picker": "✏️",
    "w_undo": "↩️",
    "w_extra_exercise": "➕",
    "w_extra_create": "➕",
    "w_extra_confirm": "➕",
    "w_extra_skip_description": "⏭️",
    "r_chart_send": "📈",
    "r_previous": "📊",
    "r_result": "📊",
    "r_correct": "✏️",
    "r_note": "📝",
    "r_note_save": "💾",
    "r_note_delete": "🗑️",
    "r_fact_save": "✅",
    "r_fact_skip": "⏭️",
}


def menu_action(text):
    """Распознаём только точные подписи шести reply-действий."""
    return REPLY_LABELS.get(text, text)


def button_label(text, action, payload=None):
    payload = payload or {}
    if text in ("←", "→"):
        return text
    if action == "navigate":
        if payload.get("_navigation") == "home" and payload.get("target") == {
            "view": "main"
        }:
            icon = "🏠"
        elif (
            text.startswith("Отдых упражнения №")
            and payload.get("target", {}).get("view") == "rest"
        ):
            icon = "⏱️"
        else:
            icon = NAV_ICONS.get(text)
    elif action == "open_editor":
        icon = "✏️" if payload.get("slot_id") else None
    elif action == "move_slot":
        icon = "⬆️" if text.endswith("Вверх") else "⬇️"
    elif action == "archive":
        icon = "🗄️" if payload.get("archived") else "♻️"
    elif action == "w_launch":
        icon = "🔢" if payload.get("mode") == "sequential" else "🔀"
    else:
        icon = ACTION_ICONS.get(action)
    if not icon or text.partition(" ")[0].rstrip("\ufe0f") == icon.rstrip("\ufe0f"):
        return text
    if icon == "➕":
        text = text.removeprefix("+ ")
    return f"{icon} {text}"
