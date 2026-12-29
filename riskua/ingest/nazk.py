"""Реєстр осіб, які вчинили корупційні правопорушення, НАЗК -> nazk_records (крок Д6б).

Опис — docs/sources/nazk.md. Увесь реєстр віддає один запит до API (JSON-масив, ≈ 52 МБ);
сервер готує відповідь ≈ 200 с, тож таймаут — SLOW_DOWNLOAD_READ_TIMEOUT. Метаданих немає:
чи змінився реєстр, видно за SHA-256 файла (ingest/base.py). Таблиця підміняється: записи з
реєстру вилучають, і вилучений запис має зникнути й тут.

ПІБ і текстів правопорушення не зберігаємо: людину представляє відбиток ПІБ із ключем
(db/person_key.py), юрособу — код. Область суду — з його назви: за збігом ПІБ і області
перевірка відсіює тезок (docs/sources/nazk.md, «Пошук за людьми»).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

from riskua.db.datasets import Table
from riskua.db.person_key import person_key
from riskua.http.limits import SLOW_DOWNLOAD_READ_TIMEOUT
from riskua.ingest.base import Dataset, IngestError, Row, legal_code

log = logging.getLogger(__name__)

ALL_DATA = "https://corruptinfo.nazk.gov.ua/ep/1.0/corrupt/getAllData"
NAME_PARTS = (
    "indLastNameOnOffenseMoment",
    "indFirstNameOnOffenseMoment",
    "indPatronymicOnOffenseMoment",
)
PERSON = "0"  # entityType.code: 0 — людина, 1 — юрособа
LEGAL_ENTITY = "1"
YEARS = range(1991, 2100)  # трапляються роки 0026 і 0201: така дата — не дата
DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

# Суди на всю країну (ВАКС, Верховний Суд, колишні вищі суди): області в них немає.
NATIONAL_COURTS = ("антикорупційн", "верховн", "касаційн")
# Основи назв областей і міст у родовому відмінку, через «|», -> код області KATOTTG. Київ і
# Київська область — один код, Крим і Севастополь — один: людина з області часто має компанію
# в столиці.
REGION_STEMS = {
    "UA01": "автономної республіки крим|республіки крим|криму|севастопол|сімферопол|ялт|керч",
    "UA05": "вінниц",
    "UA07": "волин|луцьк|ковел",
    "UA12": "дніпр|кривого рогу|криворіз|кам'янськ|нікопол|павлоград|новомосковськ|жовтих вод",
    "UA14": "донецьк|маріупол|краматорськ|слов'янськ|горлівк|макіївк|бахмут|артемівськ",
    "UA18": "житомир|бердичев",
    "UA21": "закарпат|ужгород|мукачев",
    "UA23": "запоріз|запоріжж|мелітопол|бердянськ|енергодар",
    "UA26": "івано-франківськ|коломи",
    "UA35": "кіровоград|кропивницьк|олександрі",
    "UA44": "луганськ|сєвєродонецьк|лисичанськ",
    "UA46": "львів|львова|дрогобич",
    "UA48": "миколаїв|миколаєва",
    "UA51": "одес|ізмаїл|чорноморськ|іллічівськ",
    "UA53": "полтав|кременчук",
    "UA56": "рівн",
    "UA59": "сум|конотоп|шостк",
    "UA61": "тернопіл|тернопол",
    "UA63": "харків|харкова",
    "UA65": "херсон",
    "UA68": "хмельницьк|кам'янця-подільськ",
    "UA71": "черкас|умані",
    "UA73": "чернівец|чернівц",
    "UA74": "чернігів|чернігов|ніжин",
    "UA80": "київ|києва|білої церкви|білоцерків|бровар|бориспол|ірпін",
}
STEMS = tuple((stem, code) for code, stems in REGION_STEMS.items() for stem in stems.split("|"))
OBLAST_WORD = re.compile(r"(\S+)\s+област")
CITY_WORDS = re.compile(r"(?:\bм\.|\bміста\b|\bмісті\b)\s*([^\s,()]+)(?:\s+([^\s,()]+))?")

RECORDS = Table.of(
    "nazk_records",
    "record_id person_key edrpou punishment_type articles decided_on punishment_start"
    " court_name court_region case_number",
)


@dataclass(slots=True)
class Counts:
    """Підсумок розбору для журналу."""

    records: int = 0  # записів у файлі
    people: int = 0  # записано людей
    legal_entities: int = 0  # записано юросіб
    skipped: int = 0  # людина без повного ПІБ чи юрособа без коду: зіставити нема з чим
    no_region: int = 0  # з записаних: суду немає (дисциплінарне), суд на всю країну чи не розібрано


def region_of(text: str) -> str | None:
    """Код області за основою назви області чи міста на початку тексту."""
    text = text.strip(" .,")
    return next((code for stem, code in STEMS if text.startswith(stem)), None)


def court_region(name: str | None) -> str | None:
    """Область суду з його назви; None — суду немає, він на всю країну чи назва не розібралася.

    Спершу «… області», потім місто («… м. Одеси»), а для обласних судів без цього
    («Львівський апеляційний суд») — перше слово назви.
    """
    text = " ".join((name or "").lower().replace("’", "'").replace("ʼ", "'").split())
    if not text or text.startswith("вищий") or any(word in text for word in NATIONAL_COURTS):
        return None
    if "республіки крим" in text:
        return "UA01"
    for match in OBLAST_WORD.finditer(text):
        if code := region_of(match[1]):
            return code
    for match in CITY_WORDS.finditer(text):
        if code := region_of(" ".join(part for part in match.groups() if part)):
            return code
    return region_of(text.split(" ")[0])


def parse_day(value: object) -> date | None:
    """«рррр-мм-дд» (часто з часом після T) -> дата; неіснуюча чи неправдоподібна — None."""
    match = DAY.match(str(value or ""))
    if match is None or int(match[1]) not in YEARS:
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3]))
    except ValueError:
        return None


def code_of(record: Mapping[str, Any], field: str) -> str:
    """Код довідника (entityType, punishmentType) як рядок: у JSON він буває числом."""
    nested = record.get(field)
    return str(nested.get("code")) if isinstance(nested, Mapping) else ""


def articles(record: Mapping[str, Any]) -> str | None:
    """Назви статей кодексів через «; »; у масиві трапляються порожні елементи."""
    names = [
        " ".join(str(item.get("codexArticleName") or "").split())
        for item in record.get("codexArticles") or []
        if isinstance(item, Mapping)
    ]
    return "; ".join(name for name in names if name) or None


def record_row(record: Mapping[str, Any], secret: bytes) -> tuple[object, ...] | None:
    """Запис реєстру -> рядок nazk_records; None — зіставити ні з ким (немає ПІБ чи коду)."""
    entity = code_of(record, "entityType")
    key = code = None
    if entity == PERSON:
        parts = [str(record.get(part) or "").strip() for part in NAME_PARTS]
        key = person_key(secret, " ".join(parts)) if all(parts) else None
    elif entity == LEGAL_ENTITY:
        code = legal_code(str(record.get("leRegistrationNumber") or ""))
    punishment = code_of(record, "punishmentType")
    if (key is None and code is None) or not punishment.isdigit() or record.get("id") is None:
        return None
    court = " ".join(str(record.get("courtName") or "").split()) or None
    return (
        int(record["id"]),
        key,
        code,
        int(punishment),
        articles(record),
        parse_day(record.get("sentenceDate") or record.get("decreeDate")),
        parse_day(record.get("punishmentStart")),
        court,
        court_region(court),
        str(record.get("courtCaseNumber") or "").strip() or None,
    )


def parse_records(path: Path, secret: bytes) -> Iterator[Row]:
    """Файл getAllData -> рядки nazk_records. Увесь масив — у пам'яті (≈ 200 МБ на 52 МБ JSON)."""
    with path.open("rb") as file:
        records = json.load(file)
    if not isinstance(records, list):
        raise IngestError("nazk_not_a_list")
    counts = Counts(records=len(records))
    for record in records:
        row = record_row(record, secret) if isinstance(record, Mapping) else None
        if row is None:
            counts.skipped += 1
            continue
        if row[1] is not None:
            counts.people += 1
        else:
            counts.legal_entities += 1
        counts.no_region += row[8] is None
        yield RECORDS.name, row
    log.info("nazk_parsed", extra=asdict(counts))


def nazk_dataset(secret: bytes) -> Dataset:
    """Набір НАЗК: ключ відбитка ПІБ — з налаштувань (RISKUA_PERSON_KEY), тому не стала."""
    return Dataset(
        "nazk",
        (RECORDS,),
        partial(parse_records, secret=secret),
        url=ALL_DATA,
        read_timeout=SLOW_DOWNLOAD_READ_TIMEOUT,
    )
