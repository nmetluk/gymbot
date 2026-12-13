from gymbot.catalog.journal import navigation_context
from gymbot.telegram.catalog_ui import home_link, is_home_link, nav


def test_entity_label_is_not_home_action():
    button = nav("На главную", {"view": "reports", "step": "exercise"})
    assert not is_home_link(button)
    assert button.payload["_navigation"] == "open"
    assert is_home_link(home_link())
    assert nav("Назад", {"view": "main"}).payload["_navigation"] == "back"


def test_legacy_entity_callback_keeps_destination_and_correct_journal():
    target = {"view": "reports", "step": "exercise"}
    payload = {"target": target, "_navigation": "home"}
    context = navigation_context(
        {"view": "reports"}, target, "navigate", payload, "catalog.changed"
    )
    assert payload["target"] == target
    assert context["navigation"] == "open" and context["to_screen"] == "reports"
