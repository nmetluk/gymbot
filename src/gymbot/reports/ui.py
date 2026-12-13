"""Кнопки сохраняемого маршрута R."""

from gymbot.telegram.catalog_ui import Button, Screen, nav
from gymbot.telegram.text_pages import pages


def state(step, **values):
    return dict(view="reports", step=step, **values)


def link(label, step, **values):
    return nav(label, state(step, **values))


def action(label, operation, **values):
    return Button(label, "r_" + operation, values)


class ScreenTools:
    def text_screen(self, text, rows):
        content = pages(text, limit=3700)
        page = max(0, min(self.state.get("page", 0), len(content) - 1))
        if page:
            rows.append([nav("Назад по тексту", dict(self.state, page=page - 1))])
        if page + 1 < len(content):
            rows.append([nav("Далее", dict(self.state, page=page + 1))])
        return Screen(
            content[page]
            + (f"\nСтраница {page + 1}/{len(content)}" if len(content) > 1 else ""),
            rows,
        )

    def periods(self, s):
        result = [
            [
                nav(label, dict(s, period=kind, offset=0, page=0))
                for kind, label in (
                    ("week", "Неделя"),
                    ("month", "Месяц"),
                    ("year", "Год"),
                )
            ]
        ]
        if s.get("period"):
            result.append(
                [
                    nav(
                        "Назад по периоду",
                        dict(s, offset=s.get("offset", 0) - 1, page=0),
                    ),
                    nav("Сейчас", dict(s, offset=0, page=0)),
                    nav("Вперёд", dict(s, offset=s.get("offset", 0) + 1, page=0)),
                ]
            )
        return result
