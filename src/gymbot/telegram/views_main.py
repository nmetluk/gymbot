"""Представления каталога: main."""

from gymbot import version
from gymbot.telegram.catalog_ui import Button, Screen, nav
from gymbot.telegram.messages import WELCOME


async def render(self, state):
    view = state.get("view", "main")
    if view == "main":
        rows = [
            [
                nav("Мои программы", {"view": "programs"}),
                nav("Мои упражнения", {"view": "exercises"}),
            ],
            [nav("Настройки", {"view": "settings"})],
            [Button("Начать тренировку", "train")],
            [
                nav("История тренировок", {"view": "reports", "step": "history"}),
                nav(
                    "Моя статистика",
                    {"view": "reports", "step": "stats", "period": "month"},
                ),
            ],
        ]
        draft = await self.editor.pending()
        if draft:
            rows.insert(
                0,
                [
                    nav(
                        "Продолжить черновик",
                        {"view": "editor", "id": str(draft["id"])},
                    )
                ],
            )
        return Screen(f"{WELCOME}\n\nВерсия бота: {version.SERVICE_VERSION}", rows)
