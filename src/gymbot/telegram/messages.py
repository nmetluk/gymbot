MENU = (
    "Главное меню\n"
    "Начать тренировку\nМои программы\nМои упражнения\n"
    "История тренировок\nМоя статистика\nНастройки"
)
WELCOME = (
    "🏋️ Ваш дневник тренировок\n\n"
    "Здесь можно составить программу, отмечать подходы прямо во время занятия "
    "и следить за прогрессом.\n\n"
    "Для первой тренировки откройте «📋 Мои программы». "
    "Если занятие уже идёт, вернитесь к нему командой /resume."
)
PRIVACY = (
    "Gymbot сохраняет ваши программы, результаты тренировок и заметки, "
    "чтобы показывать историю. Данные доступны вам в личном чате.\n\n"
)
INTRODUCTION = (
    PRIVACY + "Чтобы начать, создайте первую программу в «Мои программы».\n\n"
)
EMPTY_PLAN = "Пока нет сохранённой программы. Создайте программу в «Мои программы»."
NOT_READY = "Этот раздел ещё недоступен. Вы можете вернуться в главное меню: /start."
PRIVATE_ONLY = (
    "Бот работает в личном чате. Откройте личный чат с ботом и отправьте /start."
)


WELCOME_WITH_PRIVACY = WELCOME + "\n\n" + PRIVACY
INTRODUCTION_PREFIXES = (INTRODUCTION, WELCOME_WITH_PRIVACY)


def with_introduction(text):
    """Переносим первое уведомление в актуальную карточку при доставке."""
    if text.startswith(INTRODUCTION_PREFIXES):
        return text
    if text.startswith(WELCOME + "\n\n"):
        return WELCOME_WITH_PRIVACY + text.removeprefix(WELCOME + "\n\n")
    return INTRODUCTION + text
