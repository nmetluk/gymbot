"""Последняя сборка текста после ошибок и введения, до привязки кнопок."""

from gymbot.telegram.catalog_ui import nav
from gymbot.telegram.messages import (
    INTRODUCTION,
    WELCOME,
    WELCOME_WITH_PRIVACY,
    with_introduction,
)
from gymbot.telegram.text_pages import pages, units

NOTICE_FIELDS = frozenset({"_notice", "_introduction"})


def clear_notices(value):
    if isinstance(value, dict):
        return {
            key: clear_notices(item)
            for key, item in value.items()
            if key not in NOTICE_FIELDS
        }
    if isinstance(value, list):
        return [clear_notices(item) for item in value]
    return value


def finalize(screen, state):
    body = screen.text
    if body.startswith(INTRODUCTION):
        state["_introduction"] = True
        body = body.removeprefix(INTRODUCTION)
    elif body.startswith(WELCOME_WITH_PRIVACY):
        state["_introduction"] = True
        body = WELCOME + "\n\n" + body.removeprefix(WELCOME_WITH_PRIVACY)
    if state.get("_notice"):
        notice = state["_notice"] + "\n\n"
        if state.get("view", "main") == "main":
            body = WELCOME + "\n\n" + notice + body.removeprefix(WELCOME + "\n\n")
        else:
            body = notice + body
    if state.get("_introduction"):
        body = with_introduction(body)
    content = pages(body, limit=4096)
    page = max(0, min(state.get("text_page", 0), len(content) - 1))
    state["text_page"] = page
    screen.text = content[page]
    if len(content) > 1:
        caption = f"\nТекст: {page + 1}/{len(content)}"
        if units(screen.text + caption) <= 4096:
            screen.text += caption
        navigation = []
        if page:
            navigation.append(nav("Текст ←", dict(state, text_page=page - 1)))
        if page + 1 < len(content):
            navigation.append(nav("Текст →", dict(state, text_page=page + 1)))
        screen.rows.append(navigation)
    return screen
