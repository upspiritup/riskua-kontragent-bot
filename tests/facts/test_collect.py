"""Тести riskua/facts/collect.py з базою: справа за кодом, стан груп, збій однієї таблиці.

Дані вигадані: набори завантажено, компанія має запис у ЄДР, провадження, рішення АМКУ,
справу про банкрутство і звіт малого підприємства за 2025 рік.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from riskua.db.lookup import check_pool
from riskua.db.migrate import apply_pending, discover
from riskua.domain.finstat import ReportForm
from riskua.domain.models import (
    BankruptcyStage,
    CheckState,
    CompanyState,
    DebtCategory,
    DebtGroup,
    FactKind,
    Group,
    Person,
    PublisherKind,
    Source,
)
from riskua.facts import collect as collect_module
from riskua.facts.collect import LINKS_FAILED, QUERY_FAILED, collect_case

pytestmark = pytest.mark.db

CODE = "00032129"
TODAY = date(2026, 12, 21)
# Ціль швидкодії (правила, розділ 6): збір усіх фактів — до 500 мс.
MAX_SECONDS = 0.5

RUNS = [
    ("edr", "2026-12-20 03:00Z", "2026-12-20 03:13Z", "2026-11-10 09:00Z"),
    ("debtors", "2026-12-20 04:00Z", "2026-12-20 04:03Z", "2026-11-13 08:00Z"),
    ("amcu", "2026-12-06 10:00Z", "2026-12-06 10:01Z", "2026-12-04 00:00Z"),
    ("bankruptcy", "2026-12-20 05:00Z", "2026-12-20 05:01Z", "2026-12-19 18:00Z"),
    ("finstat", "2026-12-20 04:10Z", "2026-12-20 04:16Z", "2026-12-17 16:47Z"),
]
COMPANIES = [
    (1, CODE, 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПРИКЛАД"', "зареєстровано", "2015-03-02"),
    (2, CODE, 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПРИКЛАД"', "припинено", "2001-01-01"),
]


@pytest.fixture
def database(database_url) -> str:
    """База з чотирма завантаженими наборами і однією компанією."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
        conn.cursor().executemany(
            "INSERT INTO dataset_runs (dataset, status, started_at, finished_at, "
            "source_modified_at) VALUES (%s, 'loaded', %s, %s, %s)",
            RUNS,
        )
        conn.cursor().executemany(
            "INSERT INTO companies (record, edrpou, name, state, registered_on) "
            "VALUES (%s, %s, %s, %s, %s)",
            COMPANIES,
        )
        conn.execute(
            "INSERT INTO company_persons (company_record, edrpou, role, name, position) "
            "VALUES (1, %s, 'signer', 'ІВАНЕНКО ІВАН', 'керівник')",
            (CODE,),
        )
        add_debts(conn, CODE, 1000)
        conn.execute(
            "INSERT INTO amcu_records (edrpou, subject_name, decision_number, decision_date, "
            "authority, court_case, court_result, as_of) VALUES "
            "(%s, 'ТОВ \"ПРИКЛАД\"', '52/1-р/к', '2025-03-04', 'АМКУ', '910/1/25', "
            "'Про відмову у задоволенні позову', '2026-12-04')",
            (CODE,),
        )
        conn.cursor().executemany(
            "INSERT INTO bankruptcy_notices (edrpou, notice_date, firm_name, notice_type, "
            "case_number, court_name) VALUES (%s, %s, 'ТОВ \"ПРИКЛАД\"', %s, '910/1/26', "
            "'Господарський суд міста Києва')",
            [
                (
                    CODE,
                    "2026-02-03",
                    "Повідомлення про відкриття провадження у справі про банкрутство",
                ),
                (CODE, "2026-06-10", "Повідомлення про введення процедури санації"),
            ],
        )
        conn.execute(
            "INSERT INTO finstat_reports (edrpou, report_year, form, file_name, filed_at, "
            "kved, employees, revenue) VALUES (%s, 2025, 'S0110014', 'a.xml', "
            "'2026-02-10 09:00Z', '46.90', 12, 4100.2)",
            (CODE,),
        )
    return database_url


def add_debts(conn: psycopg.Connection, edrpou: str, count: int) -> None:
    with conn.cursor().copy(
        "COPY debtor_records (edrpou, debtor_name, proceeding_number, category, publisher) "
        "FROM STDIN"
    ) as copy:
        for number in range(count):
            category = "стягнення судового збору" if number % 4 == 0 else "стягнення коштів"
            copy.write_row((edrpou, 'ТОВ "ПРИКЛАД"', str(number), category, "ГУ ДПС у м. Києві"))


def execute(database_url: str, sql: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(sql)


def collect(database_url: str, edrpou: str = CODE):
    """Справа і час її збору без відкриття пулу, як у боті, де пул відкритий заздалегідь."""

    async def go():
        async with check_pool(database_url) as pool:
            await pool.wait()
            started = time.perf_counter()
            case = await collect_case(pool, edrpou, TODAY)
            return case, time.perf_counter() - started

    # Асинхронний psycopg не працює з ProactorEventLoop — типовим циклом Windows.
    return asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)


def values(case, kind: FactKind) -> list:
    return [fact.value for fact in case.of(kind)]


def test_full_case(database):
    case, _ = collect(database)
    assert values(case, FactKind.STATE) == [CompanyState.REGISTERED]
    assert values(case, FactKind.EDR_OTHER_RECORDS) == [1]
    assert [person.name for person in values(case, FactKind.SIGNER)] == ["ІВАНЕНКО ІВАН"]
    assert values(case, FactKind.ENFORCEMENT_TOTAL) == [1000]
    assert values(case, FactKind.ENFORCEMENT_BY_CATEGORY) == [
        DebtGroup(DebtCategory.OTHER, 750),
        DebtGroup(DebtCategory.COURT_FEE, 250),
    ]
    assert values(case, FactKind.ENFORCEMENT_BY_PUBLISHER) == [DebtGroup(PublisherKind.TAX, 1000)]
    [decision] = values(case, FactKind.AMCU_DECISION)
    assert (decision.number, decision.appealed, decision.overturned) == ("52/1-р/к", True, False)
    assert not case.of(FactKind.DEBTOR_NAME_MISMATCH)
    assert not case.of(FactKind.AMCU_NAME_MISMATCH)
    [bankruptcy] = values(case, FactKind.BANKRUPTCY_CASE)
    assert (bankruptcy.number, bankruptcy.stage, bankruptcy.stage_on, bankruptcy.notices) == (
        "910/1/26",
        BankruptcyStage.SANATION,
        date(2026, 6, 10),
        2,
    )
    assert not case.of(FactKind.BANKRUPTCY_NAME_MISMATCH)
    [report] = values(case, FactKind.FINANCIAL_REPORT)
    assert (report.year, report.form, report.kved, report.revenue) == (
        2025,
        ReportForm.SMALL,
        "46.90",
        Decimal("4100.2"),
    )
    # «Станом на» — дата файла набору, з якого факт.
    assert case.first(FactKind.NAME).as_of == date(2026, 11, 10)
    assert case.first(FactKind.ENFORCEMENT_TOTAL).as_of == date(2026, 11, 13)
    assert case.first(FactKind.AMCU_DECISION).as_of == date(2026, 12, 4)
    assert case.first(FactKind.BANKRUPTCY_CASE).as_of == date(2026, 12, 19)
    assert case.first(FactKind.FINANCIAL_REPORT).as_of == date(2026, 12, 17)
    states = {group: case.state(group) for group in Group}
    assert states == {
        Group.IDENTITY: CheckState.CHECKED,
        Group.OWNERSHIP: CheckState.CHECKED,
        Group.DEBTS: CheckState.CHECKED,
        Group.SANCTIONS: CheckState.NOT_CONNECTED,  # РНБО ще не підключено
        Group.COURTS: CheckState.NOT_CONNECTED,  # судових справ ще немає, банкрутство є
        Group.ACTIVITY: CheckState.CHECKED,  # фінзвітність
        Group.WEBSITE: CheckState.NOT_CONNECTED,
    }


def test_code_missing_in_edr_still_gets_debts(database):
    with psycopg.connect(database, autocommit=True) as conn:
        add_debts(conn, "11111111", 3)
    case, _ = collect(database, "11111111")
    assert values(case, FactKind.COMPANY_NOT_FOUND) == [True]
    assert values(case, FactKind.ENFORCEMENT_TOTAL) == [3]
    assert not case.of(FactKind.DEBTOR_NAME_MISMATCH)
    assert case.state(Group.IDENTITY) == CheckState.CHECKED


def test_failed_table_marks_only_its_group(database, caplog):
    execute(database, "DROP TABLE amcu_records")
    with caplog.at_level(logging.WARNING, logger="riskua.facts.collect"):
        case, _ = collect(database)
    [amcu] = [item for item in case.coverage if item.source == Source.AMCU]
    assert (amcu.state, amcu.reason) == (CheckState.UNAVAILABLE, QUERY_FAILED)
    assert not case.of(FactKind.AMCU_DECISION)
    assert case.state(Group.DEBTS) == CheckState.CHECKED
    assert values(case, FactKind.ENFORCEMENT_TOTAL) == [1000]
    [record] = [r for r in caplog.records if r.getMessage() == "check_query_failed"]
    assert (record.edrpou, record.step) == (CODE, "read_amcu")


def test_never_loaded_dataset_gives_no_facts(database):
    execute(database, "DELETE FROM dataset_runs WHERE dataset = 'debtors'")
    case, _ = collect(database)
    [debts] = [item for item in case.coverage if item.group == Group.DEBTS]
    assert (debts.state, debts.reason) == (CheckState.UNAVAILABLE, "dataset_never_loaded")
    assert not case.of(FactKind.ENFORCEMENT_TOTAL)


def test_stale_dataset_still_gives_facts(database):
    execute(
        database,
        "UPDATE dataset_runs SET finished_at = '2026-11-30 03:13Z' WHERE dataset = 'edr'",
    )
    case, _ = collect(database)
    assert case.state(Group.IDENTITY) == CheckState.STALE
    assert values(case, FactKind.STATE) == [CompanyState.REGISTERED]


def test_pool_connections_have_statement_timeout(database_url):
    async def go():
        async with check_pool(database_url) as pool, pool.connection() as conn:
            cursor = await conn.execute("SHOW statement_timeout")
            return (await cursor.fetchone())[0]

    assert asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop) == "2s"


def test_collect_case_is_fast(database, record_property):
    _, seconds = collect(database)
    # Цифра — у звіті `pytest --junitxml=… -o junit_family=legacy`: так її видно для PR.
    record_property("collect_case_ms", round(seconds * 1000, 1))
    assert seconds < MAX_SECONDS


def test_courts_group_has_bankruptcy_checked_and_court_cases_not_connected(database):
    case, _ = collect(database)
    courts = {item.source: item.state for item in case.coverage if item.group == Group.COURTS}
    assert courts == {
        Source.BANKRUPTCY: CheckState.CHECKED,
        Source.COURT_CASES: CheckState.NOT_CONNECTED,
    }


def test_branch_code_gets_parent_company(database):
    execute(
        database,
        "INSERT INTO company_branches (company_record, edrpou, code, name) "
        "VALUES (1, '00032129', '22222222', 'ФІЛІЯ')",
    )
    case, _ = collect(database, "22222222")
    assert values(case, FactKind.COMPANY_NOT_FOUND) == [True]
    assert values(case, FactKind.BRANCH_OF) == [
        Person('ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПРИКЛАД"', code=CODE)
    ]


def test_signer_in_other_company_is_a_link(database):
    execute(
        database,
        "INSERT INTO companies (record, edrpou, name, state) "
        "VALUES (3, '22222222', 'ТОВ \"ІНША\"', 'припинено')",
    )
    execute(
        database,
        "INSERT INTO company_persons (company_record, edrpou, role, name) "
        "VALUES (3, '22222222', 'founder', 'Іваненко Іван')",
    )
    case, _ = collect(database)
    [links] = values(case, FactKind.PERSON_COMPANIES)
    assert (links.name, links.companies, links.terminated) == ("ІВАНЕНКО ІВАН", 1, 1)
    assert case.state(Group.OWNERSHIP) == CheckState.CHECKED


def test_failed_links_keep_edr_facts(database, monkeypatch, caplog):
    async def timeout(*args, **kwargs):
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr(collect_module, "person_links", timeout)
    with caplog.at_level(logging.WARNING, logger="riskua.facts.collect"):
        case, _ = collect(database)
    assert [person.name for person in values(case, FactKind.SIGNER)] == ["ІВАНЕНКО ІВАН"]
    assert not case.of(FactKind.PERSON_COMPANIES)
    assert case.state(Group.IDENTITY) == CheckState.CHECKED
    reasons = {item.reason for item in case.coverage if item.group == Group.OWNERSHIP}
    assert LINKS_FAILED in reasons
    assert case.state(Group.OWNERSHIP) == CheckState.UNAVAILABLE
    assert [r.getMessage() for r in caplog.records] == ["check_links_failed"]
