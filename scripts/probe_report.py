"""Розвідка наборів (завдання 0.2): звіт у Markdown зі статистики probe_stats."""

from __future__ import annotations

from collections.abc import Iterable

from probe_stats import FieldStats, TableStats, XmlStats

# Скільки значень довідника показати в клітинці таблиці і якої найбільшої довжини.
CATEGORIES_SHOWN = 100
VALUE_LENGTH = 80
UNITS = ("Б", "КБ", "МБ", "ГБ")
UNIT_STEP = 1024
FIELDS_HEADER = (
    "| Поле | Трапляється | Заповнено | Довжина | Вид | Різних | Приклади |",
    "| --- | ---: | ---: | --- | --- | --- | --- |",
)


def human_size(size: int | None) -> str:
    """Розмір по-людськи: 1,5 МБ."""
    if size is None:
        return "—"
    value, unit = float(size), 0
    while value >= UNIT_STEP and unit < len(UNITS) - 1:
        value, unit = value / UNIT_STEP, unit + 1
    text = f"{value:.0f}" if unit == 0 else f"{value:.1f}".replace(".", ",")
    return f"{text} {UNITS[unit]}"


def number(value: int) -> str:
    """Число з розділювачем тисяч: 1 650 000."""
    return f"{value:,}".replace(",", " ")


def percent(part: int, whole: int) -> str:
    """Частка у відсотках без зайвої точності."""
    if not whole:
        return "—"
    share = 100 * part / whole
    return f"{share:.0f} %" if share >= 1 or share == 0 else "<1 %"


def cell(text: str) -> str:
    """Текст для клітинки таблиці Markdown."""
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def kind_text(stats: FieldStats) -> str:
    """Вид значень: «дата» або «ціле 97 %, текст 3 %» для змішаних."""
    total = sum(stats.kinds.values())
    if not total:
        return "—"
    common = stats.kinds.most_common(2)
    if len(common) == 1:
        return common[0][0]
    return ", ".join(f"{name} {percent(count, total)}" for name, count in common)


def examples(stats: FieldStats) -> str:
    """Часті значення довідника з кількістю або замасковані форми значень."""
    categories = stats.categories
    if categories is None:
        return " · ".join(f"`{shape}`" for shape in stats.shapes) or "—"
    shown = [f"«{_short(value)}» {number(count)}" for value, count in categories]
    rest = len(shown) - CATEGORIES_SHOWN
    text = "; ".join(shown[:CATEGORIES_SHOWN]) + (f"; ще {rest}" if rest > 0 else "")
    return text + (f"; рідкісних: {stats.rare_values}" if stats.rare_values else "")


def _short(value: str) -> str:
    return value if len(value) <= VALUE_LENGTH else value[:VALUE_LENGTH] + "…"


def field_row(name: str, stats: FieldStats) -> str:
    """Рядок таблиці полів."""
    lengths = f"{stats.min_length}–{stats.max_length}" if stats.filled else "—"
    distinct = "багато" if stats.many else number(len(stats.values))
    if stats.bad_chars:
        distinct += f", замінників: {stats.bad_chars}"
    parts = (
        f"`{name}`",
        number(stats.seen),
        percent(stats.filled, stats.seen),
        lengths,
        kind_text(stats),
        distinct,
        examples(stats),
    )
    return "| " + " | ".join(cell(part) for part in parts) + " |"


def fields_table(fields: Iterable[tuple[str, FieldStats]]) -> list[str]:
    """Таблиця полів."""
    return [*FIELDS_HEADER, *(field_row(name, stats) for name, stats in fields)]


def coverage(count: int, complete: bool, consumed: int, total: int | None) -> str:
    """Скільки прочитано: усе або частина з оцінкою повної кількості."""
    if complete:
        return f"{number(count)} (прочитано весь файл)"
    if not consumed or not total:
        return f"{number(count)} (прочитано не весь файл)"
    estimate = round(count * total / consumed)
    return f"{number(count)} з ≈ {number(estimate)} (прочитано {percent(consumed, total)} файла)"


def table_section(stats: TableStats, consumed: int, total: int | None) -> list[str]:
    """Розділ звіту про CSV."""
    delimiter = _delimiter(stats.delimiter)
    if stats.header_delimiter != stats.delimiter:
        delimiter += f" (у заголовку — {_delimiter(stats.header_delimiter)})"
    lines = [
        f"CSV, кодування {stats.encoding}, роздільник {delimiter}, колонок: {len(stats.columns)}.",
        f"Рядків: {coverage(stats.rows, stats.complete, consumed, total)}.",
    ]
    if stats.bad_rows:
        lines.append(f"Рядків з іншою кількістю полів: {number(stats.bad_rows)}.")
    if stats.error:
        lines.append(f"Розбір зупинився: {stats.error}.")
    if stats.preview:
        lines += ["", "Перші рядки даних, замасковано:", "", "```text", *stats.preview, "```"]
    return [*lines, "", *fields_table(zip(stats.columns, stats.fields, strict=True))]


def _delimiter(value: str) -> str:
    return "табуляція" if value == "\t" else f"«{value}»"


def xml_section(stats: XmlStats, consumed: int, total: int | None) -> list[str]:
    """Розділ звіту про XML."""
    lines = [
        f"XML, кодування з прологу: {stats.declared_encoding or 'не вказано'}, "
        f"корінь `{stats.root}`, запис `{stats.record_tag}`.",
        f"Записів: {coverage(stats.records, stats.complete, consumed, total)}.",
    ]
    if stats.error:
        lines.append(f"Розбір зупинився: {stats.error}.")
    parents = [
        f"`{path}` {number(count)}"
        for path, count in sorted(stats.elements.items())
        if path not in stats.fields
    ]
    if parents:
        lines.append(f"Елементи з вкладеними: {'; '.join(parents)}.")
    return [*lines, "", *fields_table(sorted(stats.fields.items()))]
