"""Ссылка для выбора чата в Telegram. Адресат и отправка остаются за автором."""

from urllib.parse import quote, urlencode

from gymbot.telegram.catalog_ui import Button


def forward_plan_button(bot_username: str, token: str) -> Button:
    link = f"https://t.me/{quote(bot_username, safe='')}?{urlencode({'start': token})}"
    return Button(
        "📤 Отправить ссылку",
        "forward_plan",
        url="https://t.me/share/url?" + urlencode({"url": link}),
    )
