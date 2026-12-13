from gymbot.telegram.text_pages import caption, pages, units


def test_telegram_text_pages_preserve_all_content_and_whole_normal_lines():
    value = ("👩‍👩‍👧‍👦" * 80 + "\n") * 20
    chunks = pages(value)
    assert "".join(chunks) == value
    assert all(units(chunk) <= 3800 for chunk in chunks)
    assert all(chunk.endswith("\n") for chunk in chunks)
    assert units(caption(value)) <= 120


def test_extreme_single_grapheme_and_long_line_are_not_lost():
    value = "я" + "\u0301" * 9000
    chunks = pages(value)
    assert "".join(chunks) == value
    assert all(units(chunk) <= 3800 for chunk in chunks)
