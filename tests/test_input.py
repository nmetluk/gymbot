from decimal import Decimal, localcontext

import pytest

from gymbot.domain import (
    Field,
    InputError,
    preview_sets,
    recognize_result,
    validate_comment,
    validate_field,
)


@pytest.mark.parametrize(
    ("field", "minimum", "maximum"),
    [
        (Field.PROGRAM, 1, 60),
        (Field.EXERCISE, 1, 80),
        (Field.DESCRIPTION, 0, 600),
        (Field.SET, 1, 40),
        (Field.COMMENT, 1, 500),
    ],
)
def test_field_boundaries(field, minimum, maximum):
    for size in (minimum, maximum):
        assert validate_field(field, "я" * size) == "я" * size
    invalid_sizes = [maximum + 1] + ([0] if minimum else [])
    for size in invalid_sizes:
        with pytest.raises(InputError) as caught:
            validate_field(field, "я" * size)
        error = caught.value
        assert (error.field, error.length) == (field, size)
        assert (error.minimum, error.maximum) == (minimum, maximum)
        assert "я" * max(size, 2) not in str(error)
        assert str(size) in str(error)
        assert f"{minimum}–{maximum}" in str(error)


@pytest.mark.parametrize("grapheme", ["е\u0301", "👩‍👩‍👧‍👦", "👍🏽", "🇷🇺"])
@pytest.mark.parametrize("field,maximum", [(Field.PROGRAM, 60), (Field.SET, 40)])
def test_graphemes_are_not_code_points(grapheme, field, maximum):
    value = grapheme * maximum
    assert validate_field(field, " \t" + value + "\n") == value
    with pytest.raises(InputError) as caught:
        validate_field(field, value + grapheme)
    assert caught.value.length == maximum + 1


@pytest.mark.parametrize("field", list(Field))
def test_preserve_internal_spaces(field):
    assert validate_field(field, " \nжим  лёжа \t") == "жим  лёжа"


@pytest.mark.parametrize("field", [Field.DESCRIPTION, Field.COMMENT])
def test_multiline_fields(field):
    value = "Первая\r\n\nВторая"
    assert validate_field(field, value) == value


@pytest.mark.parametrize("field", [Field.PROGRAM, Field.EXERCISE, Field.SET])
@pytest.mark.parametrize("separator", ["\n", "\r", "\r\n", "\u2028", "\u2029"])
def test_single_line_fields(field, separator):
    with pytest.raises(InputError):
        validate_field(field, f"10{separator}12")


@pytest.mark.parametrize("field", list(Field))
@pytest.mark.parametrize("control", ["\x00", "\x1b", "\t", "\u200b"])
def test_nonprinting_characters(field, control):
    with pytest.raises(InputError) as caught:
        validate_field(field, f"секрет{control}текст")
    assert "секрет" not in str(caught.value)
    assert "текст" not in repr(caught.value)


def test_comment_absence_and_empty_description():
    assert validate_comment(None) is None
    assert validate_comment(" запись ") == "запись"
    with pytest.raises(InputError):
        validate_comment(" \n ")
    assert validate_field(Field.DESCRIPTION, " \n ") == ""


@pytest.mark.parametrize(
    "value,expected",
    [
        ("15 15 12 10 5", ("15", "15", "12", "10", "5")),
        (" 10\t12  5 ", ("10", "12", "5")),
        (" 15 (5 кг) ", ("15 (5 кг)",)),
        ("30 сек", ("30 сек",)),
        ("до  отказа", ("до  отказа",)),
        ("\n 15 (5 кг)\n\n30 сек\n15 (5 кг)\n", ("15 (5 кг)", "30 сек", "15 (5 кг)")),
        ("10 12\n5", ("10 12", "5")),
        ("10 12\n", ("10 12",)),
        ("10\r\n12", ("10", "12")),
    ],
)
def test_preview(value, expected):
    assert preview_sets(value) == expected


@pytest.mark.parametrize("value", ["", " \t ", "\n\n", "10\n" + "а" * 41, "10\nа\x00"])
def test_preview_rejects_entire_batch(value):
    existing = ["8"]
    with pytest.raises(InputError):
        existing.extend(preview_sets(value))
    assert existing == ["8"]


@pytest.mark.parametrize(
    "value,reps,weight",
    [
        ("10", 10, None),
        ("0010", 10, None),
        ("12×2,5 кг", 12, "2.5"),
        ("15(5кг)", 15, "5"),
        ("15 (5 кг)", 15, "5"),
        (" 15  ( 5.25 КГ ) ", 15, "5.25"),
        ("15x5 кг", 15, "5"),
        ("15х5 кг", 15, "5"),
        ("15 X 0,01 кГ", 15, "0.01"),
        ("15 Х 5.0 кг", 15, "5.0"),
    ],
)
def test_recognition(value, reps, weight):
    result = recognize_result(value)
    assert result.text == value.strip()
    assert result.reps == reps
    assert result.weight_kg == (Decimal(weight) if weight else None)
    assert result.volume_kg == (Decimal(weight) * reps if weight else None)


@pytest.mark.parametrize(
    "value",
    [
        "30 сек",
        "до отказа",
        "8–10",
        "8-10",
        "10 на ногу",
        "ещё 10",
        "10!",
        "15(5кг) хвост",
        "префикс 15×5 кг",
        "15×5",
        "15 (5)",
        "15 5 кг",
        "0",
        "-1",
        "+10",
        "10.5",
        "10,5",
        "0×5 кг",
        "15×0 кг",
        "15(0,0кг)",
        "15×-5 кг",
        "15×+5 кг",
        "15×.5 кг",
        "15×5. кг",
        "15×NaN кг",
        "١٠",
        "15×5 kg",
        "15×5 кг extra",
        "15×5,5.5 кг",
    ],
)
def test_free_text_has_unknown_numbers(value):
    result = recognize_result(value)
    assert result.text == value
    assert result.reps is result.weight_kg is result.volume_kg is None


def test_recognizer_enforces_validation():
    with pytest.raises(InputError):
        recognize_result("10\n12")
    with pytest.raises(InputError):
        recognize_result("1" * 41)


def test_exact_volume_independent_of_decimal_context():
    with localcontext() as context:
        context.prec = 2
        result = recognize_result("123456789×123456789.123456789 кг")
        assert result.volume_kg == Decimal("15241578765432099.750190521")


def test_acceptance_38_public_api():
    lines = preview_sets("12×2,5 кг\n10\n30 сек\nдо отказа")
    results = [recognize_result(line) for line in lines]
    assert [result.text for result in results] == [
        "12×2,5 кг",
        "10",
        "30 сек",
        "до отказа",
    ]
    assert len(results) == 4
    assert sum(result.reps for result in results if result.reps is not None) == 22
    assert sum(result.reps is not None for result in results) == 2
    assert (
        sum(result.volume_kg for result in results if result.volume_kg is not None)
        == 30
    )
    assert sum(result.volume_kg is not None for result in results) == 1


@pytest.mark.parametrize("space", [" ", "\u00a0", "\u202f", "\u2003"])
def test_preserve_unicode_spaces(space):
    value = f"15{space}({space}5{space}кг)"
    assert validate_field(Field.SET, value) == value
    assert recognize_result(value).volume_kg == 75


@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n", "\x85", "\u2028", "\u2029"])
@pytest.mark.parametrize("field", [Field.DESCRIPTION, Field.COMMENT])
def test_unicode_multiline_fields(field, separator):
    value = f"Первая{separator}Вторая"
    assert validate_field(field, value) == value


@pytest.mark.parametrize(
    "field", [Field.PROGRAM, Field.EXERCISE, Field.SET, Field.COMMENT]
)
@pytest.mark.parametrize(
    "value", ["\u200d", "\ufe0f", "\u200d\ufe0f", "\u0301", "\u3164"]
)
def test_required_fields_need_visible_base(field, value):
    with pytest.raises(InputError) as caught:
        validate_field(field, value)
    assert caught.value.field == field
    assert caught.value.length == 1
    assert caught.value.reason == "Нужен хотя бы один видимый символ."
    assert value not in str(caught.value)


@pytest.mark.parametrize(
    "field", [Field.PROGRAM, Field.EXERCISE, Field.SET, Field.COMMENT]
)
@pytest.mark.parametrize("value", ["👩‍👩‍👧‍👦", "❤️", "е\u0301"])
def test_visible_base_with_joiners_selectors_and_combining_marks(field, value):
    assert validate_field(field, value) == value


@pytest.mark.parametrize(
    "field", [Field.PROGRAM, Field.EXERCISE, Field.SET, Field.COMMENT]
)
@pytest.mark.parametrize("value", ["\u2800", "\u2800\u2800", " \u2800 "])
def test_braille_blank_is_not_visible_content(field, value):
    with pytest.raises(InputError):
        validate_field(field, value)
    assert validate_field(field, "жим\u2800пресс") == "жим\u2800пресс"


@pytest.mark.parametrize("control", ["\x1c", "\x1d", "\x1e", "\x1f"])
@pytest.mark.parametrize(
    "template",
    ["жим{}пресс\n10", "10{}12", "{}10", "10{}", "10\n{}\n12"],
)
def test_preview_does_not_consume_control_separators(control, template):
    existing = ["8"]
    with pytest.raises(InputError):
        existing.extend(preview_sets(template.format(control)))
    assert existing == ["8"]


@pytest.mark.parametrize("separator", [" ", "\t", "\u00a0", "\u202f", "\u2003"])
def test_numeric_preview_supported_horizontal_separators(separator):
    assert preview_sets(f"10{separator}12") == ("10", "12")


@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n", "\x85", "\u2028", "\u2029"])
def test_preview_supported_line_separators(separator):
    assert preview_sets(f"10{separator}{separator}30 сек{separator}") == (
        "10",
        "30 сек",
    )


# Scotland: BLACK FLAG + tag letters g b s c t + CANCEL TAG.
_SCOTLAND = "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"


@pytest.mark.parametrize("field,maximum", [(Field.PROGRAM, 60), (Field.SET, 40)])
@pytest.mark.parametrize("emoji", [_SCOTLAND, "\U0001fae9"])
def test_tag_flags_and_new_emoji_use_consistent_unicode(field, maximum, emoji):
    value = emoji * maximum
    assert validate_field(field, value) == value
    with pytest.raises(InputError) as caught:
        validate_field(field, value + emoji)
    assert caught.value.length == maximum + 1


@pytest.mark.parametrize("tag", ["\U000e0067", "\U000e007f", "\U000e0001"])
@pytest.mark.parametrize("template", ["{}", "жим{}", "{}пресс"])
def test_unattached_tags_are_rejected(tag, template):
    with pytest.raises(InputError):
        validate_field(Field.PROGRAM, template.format(tag))


@pytest.mark.parametrize("control", ["\v", "\f"])
def test_preview_rejects_vertical_controls(control):
    with pytest.raises(InputError):
        preview_sets(f"10{control}12")


@pytest.mark.parametrize(
    "value",
    [
        "\U0001f3f4\U000e0067",
        "\U0001f3f4\U000e007f",
        "\U0001f3f4\U000e0001\U000e007f",
        "а\U000e0067\U000e007f",
    ],
)
def test_incomplete_or_unattached_tag_sequences_are_rejected(value):
    with pytest.raises(InputError):
        validate_field(Field.PROGRAM, value)
