"""Безопасная табличная выгрузка данных в CSV или Excel в памяти."""

import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO, StringIO

from xlsxwriter import Workbook

HEADERS = (
    "Дата и время",
    "Часовой пояс",
    "Программа",
    "Упражнение",
    "№ упражнения",
    "№ подхода",
    "План",
    "Факт",
    "Статус",
    "Повторы",
    "Вес, кг",
    "Объём, кг",
    "Длительность, с",
)


@dataclass(frozen=True)
class Layout:
    sheet: str
    headers: tuple[str, ...]
    numbers: frozenset[int]
    widths: tuple[int, ...]


RESULTS = Layout(
    "Результаты",
    HEADERS,
    frozenset({4, 5, 9, 10, 11, 12}),
    (27, 24, 28, 28, 15, 13, 24, 24, 16, 12, 14, 16, 19),
)
PROGRAM = Layout(
    "Программа",
    (
        "Программа",
        "Версия",
        "№ упражнения",
        "Упражнение",
        "Описание",
        "Отдых",
        "№ подхода",
        "План",
    ),
    frozenset({1, 2, 6}),
    (30, 11, 16, 28, 48, 23, 14, 27),
)
Cell = str | Decimal | int | None


def _cells(row: Sequence[Cell], layout: Layout) -> Iterable[str | Decimal | None]:
    if len(row) != len(layout.headers):
        raise ValueError("Неверное число столбцов в строке экспорта")
    for col, value in enumerate(row):
        if value is None:
            yield None
        elif col in layout.numbers:
            number = Decimal(value)
            if not number.is_finite():
                raise ValueError("Нечисловое значение в числовом столбце")
            yield number
        else:
            yield str(value)


def _csv_text(value: str) -> str:
    # Excel распознаёт формулы и после некоторых пробельных символов.
    if value.startswith(("\r", "\n", "\t", "'")) or value.lstrip().startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ):
        return "'" + value
    return value


def _csv(rows: Iterable[Sequence[Cell]], layout: Layout) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(layout.headers)
    for row in rows:
        writer.writerow(
            format(v, "f").replace(".", ",")
            if isinstance(v, Decimal)
            else _csv_text(v)
            if v is not None
            else ""
            for v in _cells(row, layout)
        )
    return output.getvalue().encode("utf-8-sig")


def _excel_number(number: Decimal) -> bool:
    # У Excel 15 значащих цифр. Особо точные значения записываем текстом.
    digits = number.as_tuple().digits
    significant = len("".join(str(d) for d in digits).rstrip("0"))
    return significant <= 15 and (not number or -307 <= number.adjusted() <= 307)


def _xlsx(rows: Iterable[Sequence[Cell]], layout: Layout) -> bytes:
    output = BytesIO()
    with Workbook(output, {"in_memory": True}) as book:
        sheet = book.add_worksheet(layout.sheet)
        heading = book.add_format(
            {"bold": True, "font_color": "#FFFFFF", "bg_color": "#285447"}
        )
        sheet.write_row(0, 0, layout.headers, heading)
        sheet.freeze_panes(1, 0)
        for column, width in enumerate(layout.widths):
            sheet.set_column(column, column, width)
        last = 0
        for last, row in enumerate(rows, 1):
            if last >= 1_048_576:
                raise ValueError("Превышено число строк листа Excel")
            for column, value in enumerate(_cells(row, layout)):
                if value is None:
                    continue
                if isinstance(value, Decimal) and _excel_number(value):
                    sheet.write_number(last, column, float(value))
                else:
                    text = format(value, "f") if isinstance(value, Decimal) else value
                    if len(text.encode("utf-16-le")) > 2 * 32767:
                        raise ValueError("Значение не помещается в ячейку Excel")
                    sheet.write_string(last, column, text)
        sheet.autofilter(0, 0, last, len(layout.headers) - 1)
    return output.getvalue()


def render_export(
    fmt: str, rows: Iterable[Sequence[Cell]], *, layout: Layout = RESULTS
) -> bytes:
    if fmt == "csv":
        return _csv(rows, layout)
    if fmt == "xlsx":
        return _xlsx(rows, layout)
    raise ValueError("Неизвестный формат экспорта")
