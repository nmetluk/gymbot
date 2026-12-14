"""Разрешённая семантика маршрута без текста полей и поискового запроса."""

SCREENS = frozenset(
    {
        "main",
        "workout",
        "reports",
        "programs",
        "exercises",
        "program",
        "program_export",
        "add",
        "slot",
        "exercise",
        "shared",
        "editor",
        "editor_busy",
        "editor_conflict",
        "exercise_slots",
        "set_actions",
        "preview",
        "settings",
        "erase_confirmation",
        "rest",
        "confirm",
        "input",
        "empty",
        "unavailable",
        "sharing",
        "publication",
        "shared_plan",
        "share_revoked",
        "program_export",
    }
)
NAVIGATION = frozenset(
    {
        "open",
        "home",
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
    elif reason in (
        "editor.cancelled",
        "workout.cancelled",
        "workout.transfer_declined",
        "reports.cancelled",
    ):
        semantic = "cancel"
    elif action == "navigate":
        semantic = payload.get(
            "_navigation", "back" if payload == source.get("back") else "open"
        )
    elif reason in ("start", "catalog.open"):
        semantic = "open"
    elif reason == "catalog.search" or (
        reason == "catalog.input"
        and source.get("view") == "input"
        and source.get("kind") == "search"
    ):
        semantic = "search"
    elif source.get("view") == "input":
        semantic = "input"
    else:
        semantic = "action"
    if semantic == "home" and target.get("view", "main") != "main":
        semantic = "open"  # Прежняя клавиша сущности с совпавшей подписью.
    return {
        "from_screen": screen(source),
        "to_screen": screen(target),
        "navigation": semantic if semantic in NAVIGATION else "action",
    }
