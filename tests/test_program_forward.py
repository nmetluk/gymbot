from urllib.parse import parse_qs, urlsplit

from gymbot.telegram.share_link import forward_plan_button


def test_forward_selects_recipient_in_telegram_and_preserves_start_parameter():
    token = "p_" + ("B_9-" * 8)
    button = forward_plan_button("ExampleTrainingBot", token)
    outer = urlsplit(button.url)
    assert (outer.scheme, outer.netloc, outer.path) == ("https", "t.me", "/share/url")
    assert parse_qs(outer.query) == {
        "url": ["https://t.me/ExampleTrainingBot?start=" + token]
    }
    assert button.display_text == "📤 Отправить ссылку"
    assert button.payload == {}
