"""Єдиний реєстр боржників: CSV у zip -> debtor_records, лише юридичні особи.

Опис файла — docs/sources/debtors.md. CSV на 3,9 ГБ у cp1251 читається потоком просто з
архіву. Людей не зберігаємо (архітектура, незмінне правило 8): рядок без коду ЄДРПОУ або з
десятизначним податковим номером людини пропускається, дату народження не читаємо зовсім.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from riskua.db.datasets import Table
from riskua.ingest.base import Dataset, Row, normalize_edrpou

log = logging.getLogger(__name__)

ENCODING = "cp1251"
# Заголовок розділено «;», а рядки даних — «,» (docs/sources/debtors.md, «Формат»).
HEADER_DELIMITER = ";"
DATA_DELIMITER = ","
# Код юрособи — 8 цифр, зрідка 9; 10 цифр — податковий номер людини, такий рядок не беремо.
MAX_LEGAL_CODE_LENGTH = 9

CODE_FIELD = "DEBTOR_CODE"
# Колонки файла в порядку колонок таблиці після edrpou. ПІБ, телефонів і пошти виконавця
# не беремо: звіту досить органу ДВС, категорії, того, хто видав документ, і номера провадження.
FIELDS = ("DEBTOR_NAME", "VP_ORDERNUM", "VD_CAT", "ORG_NAME", "PUBLISHER")
RECORDS = Table.of(
    "debtor_records",
    "edrpou debtor_name proceeding_number category enforcement_office publisher",
)

# Виконавчий документ видав податковий орган (рішення 0.3): ДПС, раніше ДФС, Міндоходів, ДПА,
# ДПІ, зокрема ОДПІ, СДПІ, МДПІ (І буває латинською). ДПС — лише окремим словом: ДПСУ — це
# прикордонна служба. Шаблон звірено з назвами в реальному файлі (docs/sources/debtors.md).
# Лише для частки в журналі: чи вважати провадження податковим боргом, вирішує facts/debts.py.
TAX_PUBLISHER_PATTERN = re.compile(
    r"\b[ОСМ]?(?:ДП[ІI]|ДПА)\b|\b(?:ДПС|ДФС)\b|податк|фіскальн|міндоход", re.IGNORECASE
)


@dataclass(slots=True)
class Counts:
    """Підсумок розбору для журналу: скільки рядків узято, пропущено і з них податкових."""

    rows: int = 0  # рядків даних у файлі
    legal: int = 0  # записано: провадження проти юросіб
    skipped: int = 0  # пропущено: боржник — людина або коду немає
    malformed: int = 0  # пропущено: полів менше, ніж колонок у заголовку
    tax: int = 0  # серед записаних: документ видав податковий орган

    def as_log(self) -> dict[str, object]:
        share = round(100 * self.tax / self.legal, 1) if self.legal else None
        return {**asdict(self), "tax_share_percent": share}


def is_tax_publisher(publisher: str | None) -> bool:
    """Чи видав виконавчий документ податковий орган (оцінка для журналу, див. вище)."""
    return bool(publisher and TAX_PUBLISHER_PATTERN.search(publisher))


def legal_code(value: str) -> str | None:
    """Код ЄДРПОУ юрособи або None: порожньо, не цифри чи податковий номер людини."""
    code = normalize_edrpou(value)
    return code if code is not None and len(code) <= MAX_LEGAL_CODE_LENGTH else None


def column_positions(header: str) -> dict[str, int]:
    """Номери потрібних колонок за заголовком; без котроїсь — формат змінився, далі не йдемо."""
    delimiter = HEADER_DELIMITER if HEADER_DELIMITER in header else DATA_DELIMITER
    names = next(csv.reader([header], delimiter=delimiter), [])
    positions = {name.strip().lstrip("﻿").upper(): i for i, name in enumerate(names)}
    missing = [name for name in (CODE_FIELD, *FIELDS) if name not in positions]
    if missing:
        raise ValueError(f"debtors_columns_missing: {', '.join(missing)}")
    return positions


def parse_csv(lines: Iterable[str]) -> Iterator[Row]:
    """Рядки CSV -> рядки debtor_records; підсумок розбору — подія debtors_parsed у журналі."""
    stream = iter(lines)
    positions = column_positions(next(stream, ""))
    width = max(positions.values()) + 1
    counts = Counts()
    for fields in csv.reader(stream, delimiter=DATA_DELIMITER):
        if not fields:
            continue
        counts.rows += 1
        values = _record(fields, positions, width, counts)
        if values is not None:
            yield RECORDS.name, values
    log.info("debtors_parsed", extra=counts.as_log())


def _record(
    fields: Sequence[str], positions: dict[str, int], width: int, counts: Counts
) -> tuple[str | None, ...] | None:
    """Один рядок файла -> значення в порядку RECORDS.columns або None, якщо його пропускаємо."""
    if len(fields) < width:
        counts.malformed += 1
        return None
    edrpou = legal_code(fields[positions[CODE_FIELD]])
    if edrpou is None:
        counts.skipped += 1
        return None
    values = tuple(fields[positions[name]].strip() or None for name in FIELDS)
    counts.legal += 1
    counts.tax += is_tax_publisher(values[-1])
    return (edrpou, *values)


def parse_archive(path: Path) -> Iterator[Row]:
    """Архів із реєстром -> рядки; CSV читається просто з архіву, без розпакування на диск."""
    with zipfile.ZipFile(path) as archive:
        members = [info for info in archive.infolist() if info.filename.lower().endswith(".csv")]
        if len(members) != 1:
            raise ValueError(f"expected one CSV in {path.name}, found {len(members)}")
        # Невідомий у cp1251 байт не має зупиняти весь набір: він стане знаком заміни.
        with (
            archive.open(members[0]) as raw,
            io.TextIOWrapper(raw, encoding=ENCODING, errors="replace", newline="") as text,
        ):
            yield from parse_csv(text)


DEBTORS = Dataset(
    key="debtors",
    package_id="506734bf-2480-448c-a2b4-90b6d06df11e",
    # У метаданих — «29-ex_csv_erb» (розширення pick_resource не враховує).
    resource_name="29-ex_csv_erb",
    tables=(RECORDS,),
    parse=parse_archive,
)
