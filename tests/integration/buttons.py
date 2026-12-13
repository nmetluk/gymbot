"""Выбор только реально выданного callback. Точные подписи имеют приоритет."""

from gymbot.telegram.button_labels import ACTION_ICONS, MENU_ICONS, NAV_ICONS

ICONS = set(ACTION_ICONS.values()) | set(MENU_ICONS.values()) | set(NAV_ICONS.values())
ICONS.update({"🏠", "⬆️", "⬇️", "♻️", "🔢", "🔀"})


def select_button(message, label):
    buttons = [b for row in message.keyboard["inline_keyboard"] for b in row]
    exact = [b for b in buttons if b["text"] == label]
    if exact:
        assert len(exact) == 1, (label, exact, message.text)
        return exact[0]
    for prefix in (False, True):
        matches = []
        for b in buttons:
            text = b["text"]
            icon, _, rest = text.partition(" ")
            candidates = [text]
            if icon in ICONS:
                candidates.append(rest)
                if icon == "➕":
                    candidates.append("+ " + rest)
            if any(s.startswith(label) if prefix else s == label for s in candidates):
                matches.append(b)
        if matches:
            assert len(matches) == 1, (label, matches, message.text)
            return matches[0]
    raise AssertionError((label, [b["text"] for b in buttons], message.text))
