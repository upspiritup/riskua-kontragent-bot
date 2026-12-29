"""Фінансова звітність підприємств (Держстат): архів року -> finstat_reports.

Опис файла — docs/sources/finstat.md. В архіві року — архів на кожну форму, у ньому — XML на
кожен поданий звіт. Беремо чотири форми: баланс і фінрезультати повного комплекту, форму малого
підприємства і форму мікропідприємства. Рядок таблиці — один поданий звіт, останній вибирають
факти. Набір накопичується: data.gov.ua тримає лише подане в поточному році (docs/decisions.md).

Архів форми розпаковується в тимчасову папку по одному: читаючи вкладений ZIP просто з архіву,
zipfile перемотував би його з початку перед кожним звітом.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.parsers import expat

from riskua.clock import KYIV
from riskua.db.datasets import Table
from riskua.ingest.base import Dataset, IngestError, Resource, Row, legal_code, newest_resource

log = logging.getLogger(__name__)

# Ресурс року: «Фінансова звітність підприємств за 2025 рік (подана у період з … по …)». Кінець
# періоду подання в назві змінюється з кожним оновленням, тож ресурс шукаємо за роком.
RESOURCE_PATTERN = re.compile(r"звітність підприємств за (\d{4}) рік", re.IGNORECASE)
# Архів форми: «FG_…_2025_S0100115.zip».
FORM_PATTERN = re.compile(r"(S\d{7})\.zip$", re.IGNORECASE)
# Ім'я звіту: «<код>_<номер документа>_<рррр-мм-дд>_<гг-хх-сс>.xml»; у 2024 році — без часу.
FILED_PATTERN = re.compile(
    r"_(\d{4})-(\d{2})-(\d{2})(?:_(\d{2})-(\d{2})-(\d{2}))?\.xml$", re.IGNORECASE
)
FILLED_PATTERN = re.compile(r"(\d{2})(\d{2})(\d{4})")
# Число без пробілів, з крапкою. Інші записи (1E+999, NaN) — не число: таке значення не має
# зупинити COPY усього набору. Так само рік і номер документа мають вкластися в колонку.
NUMBER_PATTERN = re.compile(r"-?\d{1,18}(?:\.\d{1,6})?")
INTEGER_PATTERN = re.compile(r"\d{1,9}")
YEARS = range(1991, 2100)
# Частина звітів оголошує windows-1251, а насправді записана в UTF-8 (docs/sources/finstat.md):
# спершу читаємо як UTF-8, при помилці — як windows-1251. Оголошення у файлі не діє.
ENCODINGS = ("UTF-8", "windows-1251")
EXTRACT_CHUNK_BYTES = 1024 * 1024

# Колонка суми -> теги рядка форми. Два теги — прибуток і збиток повної ф. 2 (збиток —
# додатне число): результат зі знаком. Баланс і фінрезультати повного комплекту — окремі
# файли; у формах малого й мікропідприємства — суфікс періоду: _3 звітний, _4 попередній.
SMALL_FORM: dict[str, tuple[str, ...]] = {
    "assets_start": ("A1300_3",),
    "assets_end": ("A1300_4",),
    "equity_start": ("A1495_3",),
    "equity_end": ("A1495_4",),
    "revenue": ("B2000_3",),
    "revenue_previous": ("B2000_4",),
    "net_result": ("B2350_3",),
    "net_result_previous": ("B2350_4",),
}
AMOUNTS: dict[str, dict[str, tuple[str, ...]]] = {
    "S0100115": {
        "assets_start": ("A1300",),
        "assets_end": ("B1300",),
        "equity_start": ("A1495",),
        "equity_end": ("B1495",),
    },
    "S0100215": {
        "revenue": ("A2000",),
        "revenue_previous": ("B2000",),
        "net_result": ("A2350", "A2355"),
        "net_result_previous": ("B2350", "B2355"),
    },
    "S0110014": SMALL_FORM,
    "S0111007": SMALL_FORM,
}
AMOUNT_COLUMNS = tuple(SMALL_FORM)
# Реквізити в порядку колонок kved kved_name legal_form_code address katottg.
DETAILS = ("FIRM_KVED", "FIRM_KVEDNM", "FIRM_OPFCD", "FIRM_ADR", "KATOTTG")
# Середня кількість працівників: повна ф. 1 — N3, мала й мікро — S_CH.
EMPLOYEES = ("N3", "S_CH")
HEAD = ("TIN", "FIRM_EDRPOU", "PERIOD_YEAR", "C_DOC_CNT", "D_FILL")
AMOUNT_TAGS = {tag for form in AMOUNTS.values() for tags in form.values() for tag in tags}
WANTED = frozenset({*HEAD, *DETAILS, *EMPLOYEES, *AMOUNT_TAGS})

REPORTS = Table.of(
    "finstat_reports",
    "edrpou report_year form file_name filed_at document_number filled_on kved kved_name"
    " legal_form_code address katottg employees " + " ".join(AMOUNT_COLUMNS),
)


@dataclass(slots=True)
class Counts:
    """Підсумок розбору для журналу: скільки звітів узято і чому решту пропущено."""

    files: int = 0  # XML-звітів чотирьох форм в архіві
    reports: int = 0  # записано
    unreadable: int = 0  # пропущено: XML не розбирається ні як UTF-8, ні як windows-1251
    skipped: int = 0  # пропущено: немає коду юрособи чи звітного року


def pick_latest_year(package: Mapping[str, Any]) -> Resource:
    """Ресурс за найпізніший звітний рік: у ньому основна маса звітів.

    У січні, поки ресурсу за минулий рік ще немає, це ресурс позаминулого року зі звітами,
    поданими із запізненням: вони теж додаються до таблиці.
    """
    by_year: dict[int, list[Mapping[str, Any]]] = {}
    for raw in package.get("resources") or []:
        match = RESOURCE_PATTERN.search(str(raw.get("name") or ""))
        if match is not None:
            by_year.setdefault(int(match[1]), []).append(raw)
    if not by_year:
        raise IngestError("resource_not_found: finstat")
    year = max(by_year)
    return newest_resource(by_year[year], f"finstat {year}")


def form_of(name: str) -> str | None:
    """Форма за іменем вкладеного архіву; None — архів іншої форми або не архів."""
    match = FORM_PATTERN.search(name)
    return match[1].upper() if match is not None and match[1].upper() in AMOUNTS else None


def parse_number(value: str | None) -> Decimal | None:
    """Число зі звіту: «12.5», «12,5», «1 234»; інше — None."""
    cleaned = re.sub(r"\s", "", value or "").replace(",", ".")
    return Decimal(cleaned) if NUMBER_PATTERN.fullmatch(cleaned) else None


def parse_integer(value: str | None) -> int | None:
    """Ціле зі звіту: «00001» -> 1; інше — None."""
    cleaned = (value or "").strip()
    return int(cleaned) if INTEGER_PATTERN.fullmatch(cleaned) else None


def filed_at(name: str) -> datetime | None:
    """Дата й час подання з імені файла звіту (київський час); без часу — північ."""
    match = FILED_PATTERN.search(name)
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(part or 0) for part in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=KYIV)
    except ValueError:
        return None


def filled_on(value: str | None) -> date | None:
    """D_FILL «ддммрррр» -> дата; інше — None."""
    match = FILLED_PATTERN.fullmatch(value or "")
    if match is None:
        return None
    try:
        return date(int(match[3]), int(match[2]), int(match[1]))
    except ValueError:
        return None


def amount(tags: Mapping[str, str], spec: tuple[str, ...]) -> Decimal | None:
    """Сума рядка форми; два теги — прибуток і збиток повної ф. 2: результат зі знаком."""
    numbers = [parse_number(tags.get(tag)) for tag in spec]
    if all(number is None for number in numbers):
        return None
    first, *losses = (number or Decimal(0) for number in numbers)
    return first - sum(losses, Decimal(0))


def read_tags(data: bytes) -> dict[str, str] | None:
    """XML звіту -> значення потрібних тегів; None — файл не розбирається в жодному кодуванні."""
    for encoding in ENCODINGS:
        try:
            return _read_tags(data, encoding)
        except expat.ExpatError:
            continue
    return None


def _read_tags(data: bytes, encoding: str) -> dict[str, str]:
    """Розбір expat у заданому кодуванні; порожній рядок форми (xsi:nil) — порожній текст."""
    values: dict[str, str] = {}
    text: list[str] = []
    parser = expat.ParserCreate(encoding)
    # Зовнішні сутності expat і так не вантажить; параметричні сутності DTD теж не потрібні.
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def start(*_: object) -> None:
        text.clear()

    def end(tag: str) -> None:
        if tag in WANTED:
            values[tag] = " ".join("".join(text).split())
        text.clear()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text.append
    parser.Parse(data, True)
    return values


def report_row(form: str, member: str, data: bytes, counts: Counts) -> tuple[object, ...] | None:
    """Один XML-звіт -> значення в порядку REPORTS.columns або None, якщо його пропускаємо."""
    tags = read_tags(data)
    if tags is None:
        counts.unreadable += 1
        return None
    edrpou = legal_code(tags.get("TIN") or tags.get("FIRM_EDRPOU") or "")
    year = parse_integer(tags.get("PERIOD_YEAR"))
    if edrpou is None or year not in YEARS:
        counts.skipped += 1
        return None
    counts.reports += 1
    name = member.rsplit("/", 1)[-1]
    head = (edrpou, year, form, name, filed_at(name), parse_integer(tags.get("C_DOC_CNT")))
    details = (tags.get(tag) or None for tag in DETAILS)
    employees = parse_number(tags.get(EMPLOYEES[0]) or tags.get(EMPLOYEES[1]))
    amounts = (amount(tags, AMOUNTS[form].get(column, ())) for column in AMOUNT_COLUMNS)
    return (*head, filled_on(tags.get("D_FILL")), *details, employees, *amounts)


def form_rows(path: Path, form: str, counts: Counts) -> Iterator[Row]:
    """Архів форми -> рядки; у пам'яті одночасно лише один звіт."""
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if not info.filename.lower().endswith(".xml"):
                continue
            counts.files += 1
            values = report_row(form, info.filename, archive.read(info), counts)
            if values is not None:
                yield REPORTS.name, values


def parse_archive(path: Path) -> Iterator[Row]:
    """Архів року -> рядки finstat_reports; підсумок — подія finstat_parsed у журналі."""
    counts = Counts()
    with (
        zipfile.ZipFile(path) as archive,
        tempfile.TemporaryDirectory(prefix="riskua-finstat-") as folder,
    ):
        for info in archive.infolist():
            form = form_of(info.filename)
            if form is None:
                continue
            nested = Path(folder) / f"{form}.zip"
            with archive.open(info) as source, nested.open("wb") as target:
                shutil.copyfileobj(source, target, EXTRACT_CHUNK_BYTES)
            yield from form_rows(nested, form, counts)
            nested.unlink()
    log.info("finstat_parsed", extra=asdict(counts))


FINSTAT = Dataset(
    key="finstat",
    # CKAN повертає набір під іншим ідентифікатором (6456ef0c-…), а за цим теж знаходить.
    package_id="7436ae83-dfc1-4836-9962-8af3e831c522",
    tables=(REPORTS,),
    parse=parse_archive,
    pick=pick_latest_year,
    accumulate=True,
)
