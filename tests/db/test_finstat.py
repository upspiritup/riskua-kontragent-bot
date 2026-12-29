"""Тести riskua/db/finstat.py з базою: усі звіти коду з finstat_reports."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal

import psycopg
import pytest

from riskua.db.finstat import FinstatRow, finstat_rows
from riskua.db.migrate import apply_pending, discover

pytestmark = pytest.mark.db

CODE = "00032129"
INSERT_REPORT = """
    INSERT INTO finstat_reports (edrpou, report_year, form, file_name, filed_at,
        document_number, filled_on, kved, address, employees, assets_end, net_result)
    VALUES (%s, %s, %s, %s, %s, %s, %s, '46.90', %s, %s, %s, %s)
"""
FILED = datetime(2026, 2, 27, 8, 30, tzinfo=UTC)


@pytest.fixture
def database(database_url) -> str:
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
        conn.cursor().executemany(
            INSERT_REPORT,
            [
                (
                    CODE,
                    2025,
                    "S0110014",
                    "b.xml",
                    FILED,
                    7,
                    date(2026, 2, 26),
                    "м. Київ",
                    Decimal(12),
                    Decimal("1200.5"),
                    Decimal("-50.4"),
                ),
                (CODE, 2024, "S0110014", "a.xml", None, None, None, None, None, None, None),
                (CODE, 2025, "S0100215", "c.xml", FILED, 1, None, None, None, None, None),
                ("11111111", 2025, "S0111007", "d.xml", FILED, 1, None, None, None, None, None),
            ],
        )
    return database_url


def rows(database_url: str, edrpou: str) -> tuple[FinstatRow, ...]:
    async def go():
        async with await psycopg.AsyncConnection.connect(database_url) as conn:
            return await finstat_rows(conn, edrpou)

    # Асинхронний psycopg не працює з ProactorEventLoop — типовим циклом Windows.
    return asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)


def test_all_reports_of_code_with_types(database):
    found = rows(database, CODE)
    assert [(r.report_year, r.form, r.file_name) for r in found] == [
        (2025, "S0100215", "c.xml"),
        (2025, "S0110014", "b.xml"),
        (2024, "S0110014", "a.xml"),
    ]
    small = found[1]
    assert (small.filed_at, small.document_number, small.filled_on) == (
        FILED,
        7,
        date(2026, 2, 26),
    )
    assert (small.kved, small.address, small.employees) == ("46.90", "м. Київ", Decimal(12))
    assert (small.assets_end, small.net_result, small.revenue) == (
        Decimal("1200.5"),
        Decimal("-50.4"),
        None,
    )


def test_code_without_reports_has_none(database):
    assert rows(database, "22222222") == ()
