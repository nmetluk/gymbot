"""Чистые правила ввода; содержимое полей не попадает в ошибки."""

from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import StrEnum
from unicodedata import category

import regex


class Field(StrEnum):
    PROGRAM = "программа"
    EXERCISE = "упражнение"
    DESCRIPTION = "описание"
    SET = "подход"
    COMMENT = "комментарий"


# min, max, multiline
_LIMITS = {
    Field.PROGRAM: (1, 60, False),
    Field.EXERCISE: (1, 80, False),
    Field.DESCRIPTION: (0, 600, True),
    Field.SET: (1, 40, False),
    Field.COMMENT: (1, 500, True),
}
_LINE_BREAKS = frozenset("\n\r\v\f\x85\u2028\u2029")


class InputError(ValueError):
    """Безопасная структурированная диагностика без исходного текста."""

    def __init__(self, field: Field, length: int, reason: str):
        self.field = field
        self.length = length
        self.minimum, self.maximum, _ = _LIMITS[field]
        self.reason = reason
        super().__init__(
            f"Поле «{field.value}»: длина {length}, "
            f"допустимо {self.minimum}–{self.maximum}. {reason}"
        )


def validate_field(field: Field, value: str) -> str:
    """Удалить краевые пробелы, проверить графемы и вернуть текст без нормализации."""
    value = value.strip()
    length = len(regex.findall(r"\X", value))
    minimum, maximum, multiline = _LIMITS[field]
    if not minimum <= length <= maximum:
        raise InputError(field, length, "Недопустимая длина.")
    # ZWJ и combining marks нужны для видимых Unicode-графем. Остальные
    # непечатные символы запрещены; переводы строк разрешены двум полям.
    if any(
        not (
            char.isprintable()
            or category(char) == "Zs"
            or char == "\u200d"
            or (multiline and char in "\r\n\x85\u2028\u2029")
        )
        or (not multiline and char in _LINE_BREAKS)
        for char in value
    ):
        raise InputError(field, length, "Недопустимый символ или перенос строки.")
    if minimum and not any(
        category(char)[0] in "LNPS"
        and not regex.fullmatch(r"\p{Default_Ignorable_Code_Point}", char)
        for char in value
    ):
        raise InputError(field, length, "Нужен хотя бы один видимый символ.")
    return value


def validate_comment(value: str | None) -> str | None:
    """None — отсутствие заметки; пустой текст — ошибочная попытка сохранения."""
    return None if value is None else validate_field(Field.COMMENT, value)


def preview_sets(value: str) -> tuple[str, ...]:
    """Подготовить весь пакет атомарно, сохраняя порядок и повторы."""
    # Проверяем переносы до strip: «10 12\n» уже является списком строк.
    if any(char in _LINE_BREAKS for char in value):
        candidates = [line for line in value.splitlines() if line.strip()]
    else:
        tokens = value.split()
        candidates = (
            tokens
            if tokens and all(regex.fullmatch(r"[0-9]+", token) for token in tokens)
            else [value]
        )
    if not candidates:
        raise InputError(Field.SET, 0, "Пустой список подходов.")
    return tuple(validate_field(Field.SET, item) for item in candidates)


_RESULT = regex.compile(
    r"(?P<reps>[0-9]+)(?:\s*(?:"
    r"\(\s*(?P<bracket_weight>[0-9]+(?:[.,][0-9]+)?)\s*кг\s*\)"
    r"|[×xх]\s*(?P<weight>[0-9]+(?:[.,][0-9]+)?)\s*кг))?",
    regex.IGNORECASE,
)


@dataclass(frozen=True)
class SetResult:
    text: str
    reps: int | None
    weight_kg: Decimal | None

    @property
    def volume_kg(self) -> Decimal | None:
        if self.reps is None or self.weight_kg is None:
            return None
        # Не зависеть от глобального Decimal context при больших значениях.
        with localcontext() as context:
            context.prec = 80  # исходная строка ограничена 40 графемами
            return self.weight_kg * self.reps


def recognize_result(value: str) -> SetResult:
    """Проверить строку факта и распознать только полное совпадение формата §10."""
    text = validate_field(Field.SET, value)
    match = _RESULT.fullmatch(text)
    if match is not None:
        reps = int(match["reps"])
        raw_weight = match["bracket_weight"] or match["weight"]
        weight = Decimal(raw_weight.replace(",", ".")) if raw_weight else None
        if reps > 0 and (weight is None or weight > 0):
            return SetResult(text, reps, weight)
    return SetResult(text, None, None)
