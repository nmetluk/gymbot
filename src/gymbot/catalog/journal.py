"""Разрешённая семантика маршрута без текста полей и поискового запроса."""

SCREENS = frozenset(
    {
        "main",
        "programs",
        "exercises",
        "program",
        "add",
        "slot",
        "exercise",
        "shared",
        "editor",
        "set_actions",
        "preview",
        "settings",
        "rest",
        "confirm",
        "input",
        "empty",
        "unavailable",
    }
)
NAVIGATION = frozenset(
    {
        "open",
        "back",
        "page",
        "text_page",
        "search_prompt",
        "filter",
        "resume",
        "cancel_prompt",
        "search",
        "input",
        "action",
        "cancel",
        "rejected",
        "unsupported",
    }
)


def screen(state):
    code = state.get("view", "main")
    return code if code in SCREENS else "unknown"


def navigation_context(source, target, action, payload, reason):
    if reason in ("stale", "validation"):
        semantic = "rejected"
    elif reason == "unsupported_type":
        semantic = "unsupported"
    elif reason == "editor.cancelled":
        semantic = "cancel"
    elif reason == "catalog.search" or (
        source.get("view") == "input" and source.get("kind") == "search"
    ):
        semantic = "search"
    elif action == "navigate":
        semantic = payload.get(
            "_navigation", "back" if payload == source.get("back") else "open"
        )
    elif source.get("view") == "input":
        semantic = "input"
    elif reason == "start":
        semantic = "open"
    else:
        semantic = "action"
    return {
        "from_screen": screen(source),
        "to_screen": screen(target),
        "navigation": semantic if semantic in NAVIGATION else "action",
    }
