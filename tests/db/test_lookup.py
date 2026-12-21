"""Тести riskua/db/lookup.py з базою: свіжість наборів за журналом dataset_runs."""

from __future__ import annotations

import asyncio
from datetime import date

import psycopg
import pytest

from riskua.db.lookup import Freshness, dataset_freshness
from riskua.db.migrate import apply_pending, discover

pytestmark = pytest.mark.db

INSERT_RUN = """
    INSERT INTO dataset_runs (dataset, status, started_at, finished_at, source_modified_at)
    VALUES (%s, %s, %s, %s, %s)
"""


@pytest.fixture
def database(database_url) -> str:
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
    return database_url


def add_runs(database_url: str, *runs: tuple) -> None:
    """Рядки журналу: (набір, статус, початок, кінець, дата файла)."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        for run in runs:
            conn.execute(INSERT_RUN, run)


def freshness(database_url: str, dataset: str) -> Freshness:
    async def go() -> Freshness:
        async with await psycopg.AsyncConnection.connect(database_url) as conn:
            return await dataset_freshness(conn, dataset)

    # Асинхронний psycopg не працює з ProactorEventLoop — типовим циклом Windows.
    return asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)


def test_never_loaded_dataset_has_no_dates(database):
    assert freshness(database, "edr") == Freshness(None, None)


def test_file_date_from_last_loaded_and_check_from_last_unchanged(database):
    add_runs(
        database,
        ("debtors", "loaded", "2026-12-01 03:00Z", "2026-12-01 04:00Z", "2026-11-13 08:00Z"),
        ("debtors", "unchanged", "2026-12-20 03:00Z", "2026-12-20 03:01Z", "2026-11-13 08:00Z"),
    )
    assert freshness(database, "debtors") == Freshness(date(2026, 11, 13), date(2026, 12, 20))


def test_failed_rejected_and_running_runs_do_not_count(database):
    add_runs(
        database,
        ("edr", "loaded", "2026-12-04 03:00Z", "2026-12-04 03:13Z", "2026-11-10 09:00Z"),
        ("edr", "rejected", "2026-12-11 03:00Z", "2026-12-11 03:13Z", "2026-12-09 09:00Z"),
        ("edr", "failed", "2026-12-18 03:00Z", "2026-12-18 03:01Z", None),
        ("edr", "running", "2026-12-21 03:00Z", None, None),
    )
    assert freshness(database, "edr") == Freshness(date(2026, 11, 10), date(2026, 12, 4))


def test_other_datasets_do_not_mix(database):
    add_runs(
        database,
        ("amcu", "loaded", "2026-12-06 10:00Z", "2026-12-06 10:01Z", "2026-12-01 00:00Z"),
        ("edr", "loaded", "2026-12-04 03:00Z", "2026-12-04 03:13Z", "2026-11-10 09:00Z"),
    )
    assert freshness(database, "amcu") == Freshness(date(2026, 12, 1), date(2026, 12, 6))


def test_dates_are_kyiv_dates(database):
    # 23:30 UTC 12 листопада — уже 13 листопада в Києві (UTC+2).
    add_runs(
        database,
        ("debtors", "loaded", "2026-12-20 22:10Z", "2026-12-20 22:40Z", "2026-11-12 23:30Z"),
    )
    assert freshness(database, "debtors") == Freshness(date(2026, 11, 13), date(2026, 12, 21))


def test_loaded_without_file_date_uses_load_day(database):
    add_runs(
        database,
        ("amcu", "loaded", "2026-12-06 10:00Z", "2026-12-06 10:01Z", None),
    )
    assert freshness(database, "amcu") == Freshness(date(2026, 12, 6), date(2026, 12, 6))
