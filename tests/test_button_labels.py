"""Точные подписи приложения и отличия от строк, заданных пользователем."""

import pytest

from gymbot.telegram.button_labels import button_label, menu_action
from gymbot.telegram.catalog_ui import entity_link, home_link, nav
from gymbot.telegram.text_pages import caption, units
from gymbot.telegram.transport import menu_keyboard


@pytest.mark.parametrize(
    ("label", "action", "payload", "expected"),
    [
        ("Сохранить", "save", {}, "💾 Сохранить"),
        ("Удалить", "set_delete", {}, "🗑️ Удалить"),
        ("Повторить", "repeat", {}, "🔁 Повторить"),
        ("🏋️ К тренировке", "w_hub", {}, "🏋️ К тренировке"),
        ("+ Подход", "w_add_prompt", {}, "➕ Подход"),
        ("Поочерёдно", "w_launch", {"mode": "sequential"}, "🔢 Поочерёдно"),
        ("Все сразу", "w_launch", {"mode": "all_at_once"}, "🔀 Все сразу"),
        ("Исправить №2", "r_correct", {}, "✏️ Исправить №2"),
        (
            "Фильтр программы",
            "navigate",
            {"target": {"view": "reports"}},
            "🔍 Фильтр программы",
        ),
        ("→", "w_card_page", {}, "→"),
        ("←", "w_transfer", {}, "←"),
        ("✓ 2. Сохранить", "w_credit", {}, "✓ 2. Сохранить"),
        ("15", "add", {}, "15"),
        ("№3. Настройки", "open_editor", {}, "№3. Настройки"),
        (
            "Отдых упражнения №2",
            "navigate",
            {"target": {"view": "rest"}},
            "⏱️ Отдых упражнения №2",
        ),
    ],
)
def test_action_captions(label, action, payload, expected):
    assert button_label(label, action, payload) == expected


def test_names_and_caption_limit():
    assert home_link().display_text == "🏠 На главную"
    assert nav("Назад", {"view": "main"}).display_text == "⬅️ Назад"
    for name in ("🏠 На главную", "Назад", "Настройки", "🧑‍🍳" * 50):
        link = entity_link(name, {"view": "reports", "step": "exercise"})
        assert link.display_text == name
        assert link.payload["_navigation"] == "open"
        assert units(caption(link.display_text)) <= 120
    dynamic = button_label("Повторить: " + "🏋" * 90, "w_repeat")
    assert units(caption(dynamic)) <= 120


def test_reply_labels_exact_old_and_new():
    emitted = [[b.text for b in row] for row in menu_keyboard().keyboard]
    assert emitted == [
        ["🏋️ Начать тренировку"],
        ["📋 Мои программы", "💪 Мои упражнения"],
        ["🗓️ История тренировок", "📊 Моя статистика"],
        ["⚙️ Настройки"],
    ]
    for row in emitted:
        for label in row:
            plain = label.split(" ", 1)[1]
            assert menu_action(label) == menu_action(plain) == plain
    assert menu_action("🧑‍🍳 Настройки") == "🧑‍🍳 Настройки"
