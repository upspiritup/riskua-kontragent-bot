"""«Зведені відомості» АМКУ про змову на торгах: xlsx із папки власника -> amcu_records.

Опис файлів — docs/sources/amcu.md. Сайти АМКУ закриті для сервера, тож знімки «станом на»
власник завантажує в браузері й кладе в папку на сервері (base.Inbox). Знімок містить рішення
за три роки до своєї дати, а між знімками АМКУ виправляє коди й номери і прибирає частину
рішень, тому знімки об'єднуються від найновішого (merge). ФОП та інших людей не зберігаємо
(архітектура, незмінне правило 8): лише юрособи з кодом ЄДРПОУ.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime
from itertools import chain, islice
from pathlib import Path
from typing import NamedTuple

from python_calamine import CalamineWorkbook

from riskua.db.datasets import Table
from riskua.ingest.base import Dataset, Inbox, Row, inbox_files, legal_code

log = logging.getLogger(__name__)

SUFFIX = ".xlsx"
SHEET = "База"
# Клітинка «Станом на», шапка і рядок нумерації колонок — у перших рядках аркуша.
HEAD_ROWS = 10
AS_OF_LABEL = "станом на"
# Шапка — рядок назв колонок і два під ним: там підзаголовки «Назва суду», «Примітки» тощо.
CODE_HEADER = "ідентифікаційний номер"
HEADER_DEPTH = 3
# Знімок містить рішення, датовані впродовж трьох років до «станом на» (docs/sources/amcu.md):
# стільки учасника, якого притягували до відповідальності за змову, не допускають до закупівель.
WINDOW_YEARS = 3
# Людина: «ФОП …», «Фізична особа-підприємець …» або десятизначний податковий номер.
PERSON_PREFIXES = ("фоп", "фізична особа")
PERSON_CODE_LENGTH = 10
# Рядок нумерації колонок під шапкою (0, А, В, 1, …): усі значення не довші за два знаки.
NUMBERING_MAX_CHARS = 2
MONTHS = 12
# «-» у файлі означає «немає».
EMPTY_MARKS = frozenset({"", "-"})
# Дата буває текстом: 29.05.2020, «29 05 2020», 29/10/2019 і з Excel у форматі США 7/27/2023.
DATE_PATTERN = re.compile(r"(\d{1,2})([./ ])(\d{1,2})\2(\d{4})")
# Код буває з пробілом («00 179000»), крапкою на початку і з літерою О замість нуля.
CODE_NOISE = re.compile(r"[\s.]")
LETTER_O = str.maketrans("ОоOo", "0000")
NUMBER_NOISE = re.compile(r"[\s№]")

# Назва колонки в шапці (див. header_text) -> поле запису.
HEADERS = {
    CODE_HEADER: "code",
    "суб'єкт господарювання, який вчинив порушення": "subject_name",
    "№ рішення у справі": "decision_number",
    "дата рішення у справі": "decision_date",
    "орган амку, що прийняв рішення": "authority",
    "№ судової справи": "court_case",
    "назва суду": "court_name",
    "дата рішення": "court_dates",
    "зміст рішення": "court_result",
    "рішення за результатами - №": "review_number",
    "рішення за результатами - дата": "review_dates",
    "рішення за результатами - зміст": "review_result",
    "примітки": "note",
}


class Record(NamedTuple):
    """Рядок amcu_records у порядку колонок таблиці (міграція 0004_amcu.sql)."""

    edrpou: str
    subject_name: str | None
    decision_number: str | None
    decision_date: date
    authority: str | None
    court_case: str | None
    court_name: str | None
    court_dates: str | None
    court_result: str | None
    review_number: str | None
    review_dates: str | None
    review_result: str | None
    note: str | None
    as_of: date


RECORDS = Table("amcu_records", Record._fields)
type Key = tuple[str, str, date]


@dataclass(slots=True)
class Counts:
    """Підсумок розбору для журналу: скільки рядків записано і чому решту пропущено."""

    files: int = 0
    rows: int = 0  # рядків із записами в усіх файлах
    people: int = 0  # пропущено: ФОП або інша людина
    no_code: int = 0  # пропущено: немає коду ЄДРПОУ (іноземна компанія, рядок без коду)
    malformed: int = 0  # пропущено: дата рішення не розпізналася
    superseded: int = 0  # пропущено: за цю дату відповідає новіший знімок або запис уже взято
    duplicates: int = 0  # пропущено: такий самий рядок у тому самому файлі
    written: int = 0  # записано в таблицю


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Один файл: дата «станом на» і записи юросіб у порядку рядків."""

    as_of: date
    records: list[Record]


def text(value: object) -> str | None:
    """Значення клітинки як текст: пробіли й переноси згорнуто, порожнє чи «-» — None."""
    if isinstance(value, date):
        return f"{value:%d.%m.%Y}"
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # числа calamine віддає дробовими: номер 52 — це 52.0
    result = " ".join(str(value).split()) if value is not None else ""
    return None if result in EMPTY_MARKS else result


def header_text(value: object) -> str:
    """Назва колонки для порівняння: без виносок «*» і «#», малими, з однаковим апострофом."""
    raw = str(value or "").replace("’", "'").replace("ʼ", "'").replace("*", "").replace("#", "")
    return " ".join(raw.split()).lower()


def parse_date(value: object) -> date | None:
    """Дата з клітинки: дата Excel або текст (див. DATE_PATTERN); інше — None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    match = DATE_PATTERN.fullmatch(" ".join(str(value or "").split()))
    if match is None:
        return None
    first, separator, second, year = match.groups()
    day, month = int(first), int(second)
    if separator == "/" and month > MONTHS:
        day, month = month, day  # формат США з Excel: місяць перший
    try:
        return date(int(year), month, day)
    except ValueError:
        return None


def clean_code(value: object) -> str:
    """Ідентифікаційний номер із клітинки: без пробілів і крапок, літера О стає нулем."""
    if isinstance(value, float):
        value = int(value) if value.is_integer() else ""
    return CODE_NOISE.sub("", "" if value is None else str(value)).translate(LETTER_O)


def is_person(name: str | None, code: str) -> bool:
    """ФОП чи інша людина: за назвою або за десятизначним податковим номером."""
    if (name or "").lower().startswith(PERSON_PREFIXES):
        return True
    return code.isdigit() and len(code) == PERSON_CODE_LENGTH


def is_record_row(cells: Sequence[object]) -> bool:
    """Рядок із записом: не порожній і не нумерація колонок під шапкою (0, А, В, 1 …)."""
    return any(len(value) > NUMBERING_MAX_CHARS for value in map(text, cells) if value)


def window_start(as_of: date) -> date:
    """Межа знімка: рішення, датовані після неї, він містить сам; давніші — лише старші знімки."""
    try:
        return as_of.replace(year=as_of.year - WINDOW_YEARS)
    except ValueError:  # 29 лютого
        return as_of.replace(year=as_of.year - WINDOW_YEARS, day=28)


def find_as_of(head: Sequence[Sequence[object]], name: str) -> date:
    """Дата «станом на»: у клітинці з цими словами або праворуч від неї (у файлах — O1 і P1)."""
    for row in head:
        for index, value in enumerate(row):
            label = header_text(value)
            if label.startswith(AS_OF_LABEL):
                candidates = [label.removeprefix(AS_OF_LABEL), *row[index + 1 :]]
                found = next(filter(None, map(parse_date, candidates)), None)
                if found is not None:
                    return found
    raise ValueError(f"amcu_as_of_missing: {name}")


def column_positions(head: Sequence[Sequence[object]]) -> tuple[dict[str, int], int]:
    """Номери колонок за шапкою і номер першого рядка після неї.

    Без котроїсь колонки формат змінився — далі не йдемо, щоб не записати поле не туди.
    """
    names = [[header_text(value) for value in row] for row in head]
    top = next((i for i, row in enumerate(names) if CODE_HEADER in row), None)
    if top is None:
        raise ValueError("amcu_header_missing")
    positions: dict[str, int] = {}
    for row in names[top : top + HEADER_DEPTH]:
        positions.update({HEADERS[name]: i for i, name in enumerate(row) if name in HEADERS})
    missing = sorted(set(HEADERS.values()) - positions.keys())
    if missing:
        raise ValueError(f"amcu_columns_missing: {', '.join(missing)}")
    return positions, top + HEADER_DEPTH


def make_record(
    cells: Sequence[object], columns: Mapping[str, int], as_of: date, counts: Counts
) -> Record | None:
    """Рядок аркуша -> запис юрособи або None, якщо рядок пропускаємо (див. Counts)."""
    values = {field: cells[i] if i < len(cells) else None for field, i in columns.items()}
    code = clean_code(values["code"])
    if is_person(text(values["subject_name"]), code):
        counts.people += 1
        return None
    edrpou = legal_code(code)
    if edrpou is None:
        counts.no_code += 1
        return None
    decided = parse_date(values["decision_date"])
    if decided is None:
        counts.malformed += 1
        return None
    fields: dict[str, object] = {name: text(value) for name, value in values.items()}
    fields.update(edrpou=edrpou, decision_date=decided, as_of=as_of)
    return Record._make(fields[name] for name in Record._fields)


@contextmanager
def open_rows(path: Path) -> Iterator[Iterator[Sequence[object]]]:
    """Рядки аркуша «База»; книга закривається на виході. Порожня клітинка — ""."""
    with CalamineWorkbook.from_path(path) as book:
        if SHEET not in book.sheet_names:
            raise ValueError(f"amcu_sheet_missing: {path.name}")
        yield book.get_sheet_by_name(SHEET).iter_rows()


def read_as_of(path: Path) -> date:
    """Дата «станом на» файла: для відбитка папки й журналу завантажень."""
    with open_rows(path) as rows:
        return find_as_of(list(islice(rows, HEAD_ROWS)), path.name)


def read_snapshot(path: Path, counts: Counts) -> Snapshot:
    """Файл -> дата «станом на» і записи юросіб; пропущені рядки рахуються в counts."""
    records = []
    with open_rows(path) as rows:
        head = list(islice(rows, HEAD_ROWS))
        as_of = find_as_of(head, path.name)
        columns, start = column_positions(head)
        for cells in chain(head[start:], rows):
            if is_record_row(cells):
                counts.rows += 1
                record = make_record(cells, columns, as_of, counts)
                if record is not None:
                    records.append(record)
    counts.files += 1
    return Snapshot(as_of, records)


def identity(record: Record) -> Key:
    """Той самий запис у різних знімках: код, номер рішення без «№» і пробілів, дата рішення."""
    number = NUMBER_NOISE.sub("", record.decision_number or "").lower()
    return record.edrpou, number, record.decision_date


def merge(snapshots: Iterable[Snapshot], counts: Counts) -> Iterator[Record]:
    """Записи всіх знімків без повторів, від найновішого знімка до найстаршого.

    Знімок відповідає за рішення, датовані після його межі (window_start): старший знімок дає
    лише давніші рішення, бо новіший уже має виправлені коди й номери і не має прибраних
    рішень. Запис, узятий із новішого знімка, зі старших не береться. Однакові рядки одного
    файла пишуться один раз, а різні рядки одного рішення (кілька судів) — усі.
    """
    boundary = date.max
    taken: set[Key] = set()
    for snapshot in sorted(snapshots, key=lambda item: item.as_of, reverse=True):
        own: set[Key] = set()
        kept: set[Record] = set()
        for record in snapshot.records:
            key = identity(record)
            if record.decision_date > boundary or key in taken:
                counts.superseded += 1
            elif record in kept:
                counts.duplicates += 1
            else:
                kept.add(record)
                own.add(key)
                yield record
        taken |= own
        boundary = min(boundary, window_start(snapshot.as_of))


def parse_folder(folder: Path) -> Iterator[Row]:
    """Усі знімки з папки -> рядки amcu_records; підсумок — подія amcu_parsed у журналі."""
    counts = Counts()
    snapshots = [read_snapshot(path, counts) for path in inbox_files(folder, SUFFIX)]
    for record in merge(snapshots, counts):
        counts.written += 1
        yield RECORDS.name, record
    log.info("amcu_parsed", extra=asdict(counts))


AMCU = Dataset(
    key="amcu",
    tables=(RECORDS,),
    parse=parse_folder,
    inbox=Inbox(suffix=SUFFIX, as_of=read_as_of),
)
