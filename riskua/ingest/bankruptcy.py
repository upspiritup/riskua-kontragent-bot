"""Відомості про справи про банкрутство (ДСА): CSV -> bankruptcy_notices, лише юридичні особи.

Опис файла — docs/sources/bankruptcy.md. Рядок — оголошення у справі: відкриття провадження,
санація, визнання банкрутом, аукціон тощо. Оголошень про закриття справи в наборі немає.
Людей не зберігаємо (архітектура, незмінне правило 8): оголошення щодо фізичних осіб
(неплатоспроможність, код із 10 цифр) і рядки без коду пропускаються.
"""

from __future__ import annotations

import csv
import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from riskua.db.datasets import Table
from riskua.ingest.base import Dataset, Row, legal_code

log = logging.getLogger(__name__)

# UTF-8; «-sig» — на випадок, якщо файл колись прийде з BOM.
ENCODING = "utf-8-sig"
DELIMITER = "\t"
# Дата оголошення — лише «дд.мм.рррр» (docs/sources/bankruptcy.md).
DATE_PATTERN = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")

CODE_FIELD = "firm_edrpou"
DATE_FIELD = "date"
# Колонки файла в порядку колонок таблиці після edrpou і notice_date. Дат аукціонів і строку
# реєстрації на них не беремо: для сигналів вони не потрібні.
FIELDS = ("firm_name", "number", "type", "case_number", "court_name")
NOTICES = Table.of(
    "bankruptcy_notices",
    "edrpou notice_date firm_name notice_number notice_type case_number court_name",
)


@dataclass(slots=True)
class Counts:
    """Підсумок розбору для журналу: скільки оголошень узято і чому решту пропущено."""

    rows: int = 0  # рядків даних у файлі
    legal: int = 0  # записано: оголошення щодо юросіб
    skipped: int = 0  # пропущено: боржник — людина або коду немає
    malformed: int = 0  # пропущено: полів менше, ніж колонок у заголовку
    bad_dates: int = 0  # серед записаних: дата є, але не розпізналася (записано без дати)


def clean(value: str) -> str | None:
    """Поле файла: назви доповнено пробілами до сталої ширини, буває й перенос рядка."""
    return " ".join(value.split()) or None


def parse_date(value: str | None) -> date | None:
    """Дата оголошення «дд.мм.рррр»; інше — None."""
    match = DATE_PATTERN.fullmatch(value or "")
    if match is None:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def column_positions(header: Sequence[str]) -> dict[str, int]:
    """Номери потрібних колонок за заголовком; без котроїсь — формат змінився, далі не йдемо."""
    positions = {name.strip().lstrip("﻿").lower(): i for i, name in enumerate(header)}
    missing = [name for name in (CODE_FIELD, DATE_FIELD, *FIELDS) if name not in positions]
    if missing:
        raise ValueError(f"bankruptcy_columns_missing: {', '.join(missing)}")
    return positions


def parse_csv(lines: Iterable[str]) -> Iterator[Row]:
    """Рядки CSV -> рядки bankruptcy_notices; підсумок — подія bankruptcy_parsed у журналі."""
    reader = csv.reader(lines, delimiter=DELIMITER)
    positions = column_positions(next(reader, []))
    width = max(positions.values()) + 1
    counts = Counts()
    for fields in reader:
        if not fields:
            continue
        counts.rows += 1
        values = _record(fields, positions, width, counts)
        if values is not None:
            yield NOTICES.name, values
    log.info("bankruptcy_parsed", extra=asdict(counts))


def _record(
    fields: Sequence[str], positions: dict[str, int], width: int, counts: Counts
) -> tuple[object, ...] | None:
    """Один рядок файла -> значення в порядку NOTICES.columns або None, якщо його пропускаємо."""
    if len(fields) < width:
        counts.malformed += 1
        return None
    edrpou = legal_code(fields[positions[CODE_FIELD]])
    if edrpou is None:
        counts.skipped += 1
        return None
    raw_date = clean(fields[positions[DATE_FIELD]])
    notice_date = parse_date(raw_date)
    counts.bad_dates += raw_date is not None and notice_date is None
    counts.legal += 1
    return (edrpou, notice_date, *(clean(fields[positions[name]]) for name in FIELDS))


def parse_file(path: Path) -> Iterator[Row]:
    """Файл набору -> рядки; невідомий байт стає знаком заміни, а не зупиняє весь набір."""
    with path.open(encoding=ENCODING, errors="replace", newline="") as file:
        yield from parse_csv(file)


BANKRUPTCY = Dataset(
    key="bankruptcy",
    package_id="544d4dad-0b6d-4972-b0b8-fb266829770f",
    # У метаданих — з «.csv» (розширення pick_resource не враховує).
    resource_name="vidomosti-pro-spravi-pro-bankrutstvo",
    tables=(NOTICES,),
    parse=parse_file,
)
