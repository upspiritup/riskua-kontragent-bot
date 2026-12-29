"""Тести riskua/ingest/nazk.py: реєстр НАЗК -> nazk_records без імен, область суду з назви.

Зразок вигаданий (tests/fixtures/nazk/getAllData_sample.json): люди з повним ПІБ і без по
батькові, дисциплінарне стягнення, юрособи з кодом і без, порожній елемент масиву.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from pathlib import Path

import httpx
import psycopg
import pytest

from riskua.db.migrate import apply_pending, discover
from riskua.db.person_key import person_key
from riskua.http.client import HttpClient
from riskua.http.limits import SLOW_DOWNLOAD_READ_TIMEOUT
from riskua.ingest.base import Context, run
from riskua.ingest.nazk import (
    ALL_DATA,
    RECORDS,
    court_region,
    nazk_dataset,
    parse_day,
    parse_records,
)

SAMPLE = Path(__file__).parents[1] / "fixtures" / "nazk" / "getAllData_sample.json"
SECRET = bytes.fromhex("ab" * 32)
LUTSK = "Луцький міськрайонний суд Волинської області"
CONFLICT = "Порушення обмежень щодо сумісництва та суміщення з іншими видами діяльності"


@pytest.mark.parametrize(
    ("court", "region"),
    [
        (LUTSK, "UA07"),
        ("Тернопільський міськрайонний суд Тернопільської області", "UA61"),
        ("Ужгородський міськрайонний суд Закарпатської області", "UA21"),
        ("Івано-Франківський міський суд Івано-Франківської області", "UA26"),
        ("Яворівський районний суд Львівської області", "UA46"),
        ("Бориспільський міськрайонний суд Київської області", "UA80"),
        ("Кам'янець-Подільський міськрайонний суд Хмельницької області", "UA68"),
        ("Приморський районний суд м. Одеси", "UA51"),
        ("Шевченківський районний суд міста Києва", "UA80"),
        ("Солом'янський районний суд м.Києва", "UA80"),
        # Назва району збігається з назвою іншої області: рішає місто.
        ("Дніпровський районний суд м. Києва", "UA80"),
        ("Київський районний суд м. Харкова", "UA63"),
        ("Дніпровський районний суд м. Кам’янського", "UA12"),
        ("Центрально-Міський районний суд м. Кривого Рогу", "UA12"),
        ("Жовтневий районний суд м. Маріуполя", "UA14"),
        ("Автозаводський районний суд м. Кременчука", "UA53"),
        ("Ленінський районний суд м. Кіровограда", "UA35"),
        ("Залізничний районний суд м. Сімферополя", "UA01"),
        ("Ленінський районний суд м. Севастополя", "UA01"),
        ("Першотравневий районний суд м. Чернівців", "UA73"),
        ("Новозаводський районний суд м. Чернігова", "UA74"),
        ("Ковпаківський районний суд м. Суми", "UA59"),
        ("Комунарський районний суд м. Запоріжжя", "UA23"),
        ("Корольовський районний суд м. Житомира", "UA18"),
        # Обласні суди без «області» й міста — за першим словом.
        ("Львівський апеляційний суд", "UA46"),
        ("Київський апеляційний суд", "UA80"),
        ("Дніпровський апеляційний суд", "UA12"),
        ("Кропивницький апеляційний суд", "UA35"),
        ("Апеляційний суд Харківської області", "UA63"),
        ("Апеляційний суд міста Києва", "UA80"),
        ("Київський окружний адміністративний суд", "UA80"),
        # Суди на всю країну і порожні назви — без області.
        ("Вищий антикорупційний суд", None),
        ("Апеляційна палата Вищого антикорупційного суду", None),
        ("Верховний Суд", None),
        ("Касаційний кримінальний суд у складі Верховного Суду", None),
        ("Вищий спеціалізований суд України з розгляду цивільних і кримінальних справ", None),
        ("Якийсь невідомий суд", None),
        ("", None),
        (None, None),
    ],
)
def test_court_region(court, region):
    assert court_region(court) == region


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2024-03-15T00:00:00", date(2024, 3, 15)),
        ("2024-03-15", date(2024, 3, 15)),
        ("0026-05-12T00:00:00", None),
        ("2023-02-30", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_day(value, expected):
    assert parse_day(value) == expected


def test_records_have_keys_codes_and_regions_but_no_names(caplog):
    with caplog.at_level(logging.INFO, logger="riskua.ingest.nazk"):
        rows = list(parse_records(SAMPLE, SECRET))
    assert {table for table, _ in rows} == {RECORDS.name}
    by_id = {values[0]: values for _, values in rows}
    assert sorted(by_id) == [101, 102, 104, 106]
    assert by_id[101] == (
        101,
        person_key(SECRET, "Приклад Петро Петрович"),
        None,
        0,
        CONFLICT,
        date(2024, 3, 15),
        date(2024, 4, 1),
        LUTSK,
        "UA07",
        "161/123/24",
    )
    # Дисциплінарне стягнення: дата наказу, суду й області немає.
    assert by_id[102][3:] == (1, None, date(2025, 6, 2), None, None, None, None)
    # Юрособа: код доповнено нулями, відбитка немає; статті — через «; », без зайвих пробілів.
    assert by_id[104][1:5] == (None, "01234567", 0, "Зловживання впливом; Службове підроблення")
    assert by_id[104][8] is None
    # Апостроф будь-яким знаком — той самий відбиток; рік 0026 — не дата.
    assert by_id[106][1] == person_key(SECRET, "Мар'яненко Ольга Петрівна")
    assert (by_id[106][5], by_id[106][8], by_id[106][9]) == (None, "UA80", "761/5/26")
    text = repr(rows)
    assert "Приклад" not in text
    assert "ЗРАЗОК" not in text
    [record] = [r for r in caplog.records if r.getMessage() == "nazk_parsed"]
    counts = (record.records, record.people, record.legal_entities, record.skipped)
    assert counts == (7, 3, 1, 3)
    assert record.no_region == 2


def test_dataset_is_a_slow_direct_url():
    dataset = nazk_dataset(SECRET)
    assert (dataset.key, dataset.url, dataset.package_id) == ("nazk", ALL_DATA, "")
    assert dataset.read_timeout == SLOW_DOWNLOAD_READ_TIMEOUT
    assert not dataset.accumulate


@pytest.mark.db
def test_registry_is_loaded_then_unchanged(database_url, tmp_path):
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
    body = SAMPLE.read_bytes()

    def registry(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if str(request.url) == ALL_DATA else 404, content=body)

    async def go():
        transport = httpx.MockTransport(registry)
        async with HttpClient("mailto:test@example.com", transport=transport) as http:
            return await run(nazk_dataset(SECRET), Context(database_url, tmp_path, http))

    first = asyncio.run(go())
    assert (first.status, first.row_count) == ("loaded", 4)
    assert asyncio.run(go()).status == "unchanged"
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "SELECT record_id, edrpou, court_region FROM nazk_records ORDER BY record_id"
        ).fetchall()
    assert rows == [
        (101, None, "UA07"),
        (102, None, None),
        (104, "01234567", None),
        (106, None, "UA80"),
    ]
