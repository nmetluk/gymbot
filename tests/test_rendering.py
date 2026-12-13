"""Финальный экран проверяется после всех уведомлений и введения."""

import pytest

from gymbot.catalog.rendering import finalize
from gymbot.telegram.catalog_ui import Screen
from gymbot.telegram.messages import INTRODUCTION
from gymbot.telegram.text_pages import units


@pytest.mark.parametrize("line", ["x" * 4070, "🧩" * 2047, "🧩" * 2300])
def test_final_message_keeps_content_with_all_prefixes_and_unicode(line):
    state = {"view": "reports", "step": "note_input", "_notice": "Ошибка ввода. " * 10}
    content = []
    for number in range(10):
        state["text_page"] = number
        rendered = finalize(Screen(INTRODUCTION + line, []), state)
        assert units(rendered.text) <= 4096
        content.append(rendered.text)
        if not any(b.text == "Текст →" for row in rendered.rows for b in row):
            break
    else:
        pytest.fail("Конечное сообщение должно иметь конечное число страниц")
    assert content[0].startswith(INTRODUCTION)
    assert "Ошибка ввода." in "".join(content)
    if units(line) <= 4096:
        assert any(line in page for page in content)
    else:
        assert sum(page.count("🧩") for page in content) == len(line)
