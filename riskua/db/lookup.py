"""Запити перевірки: читання бази для збору фактів за ЄДРПОУ.

Функції приймають асинхронне з'єднання і повертають frozen-dataclass рядків, а не кортежі.
Пул з'єднань створює той, хто викликає: у тестах — фікстура, у 1.9 — бот через usecases.
Дати — за київським часом, як clock.today(): від них рахуються «станом на» і застарілість.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from psycopg.rows import TupleRow

from riskua.clock import KYIV

type AsyncConnection = psycopg.AsyncConnection[TupleRow]

# Дата файла — з останнього завантаження, яке підмінило таблиці; якщо джерело не дало дати
# файла, — день самого завантаження. Вдала перевірка — loaded або unchanged: ми переконалися,
# що новішого файла немає (правила, розділ 6). Київську дату рахує Python, а не база: стара
# база часових поясів у PostgreSQL не знає Europe/Kyiv.
FRESHNESS = """
    SELECT
        (SELECT coalesce(source_modified_at, finished_at)
         FROM dataset_runs WHERE dataset = %(dataset)s AND status = 'loaded'
         ORDER BY started_at DESC LIMIT 1),
        (SELECT finished_at
         FROM dataset_runs WHERE dataset = %(dataset)s AND status IN ('loaded', 'unchanged')
         ORDER BY started_at DESC LIMIT 1)
"""


@dataclass(frozen=True, slots=True)
class Freshness:
    """Свіжість набору за журналом dataset_runs; None — такого завантаження ще не було.

    file_date — дата файла, з якого зараз таблиці: «станом на» у звіті.
    checked_on — день останньої вдалої перевірки джерела.
    """

    file_date: date | None
    checked_on: date | None


def kyiv_date(moment: datetime | None) -> date | None:
    """День за київським часом для моменту з бази (timestamptz)."""
    return moment.astimezone(KYIV).date() if moment else None


async def dataset_freshness(conn: AsyncConnection, dataset: str) -> Freshness:
    """Свіжість набору: дата файла і день останньої вдалої перевірки джерела."""
    cursor = await conn.execute(FRESHNESS, {"dataset": dataset})
    row = await cursor.fetchone()
    file_moment, checked_moment = row if row else (None, None)
    return Freshness(kyiv_date(file_moment), kyiv_date(checked_moment))
