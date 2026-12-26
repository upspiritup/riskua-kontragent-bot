"""Тести riskua/db/lookup.py з базою: свіжість наборів, вибір запису ЄДР, особи запису."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import psycopg
import pytest

from riskua.db.lookup import (
    BranchParentRow,
    CompanyRow,
    Freshness,
    amcu_rows,
    bankruptcy_rows,
    company_persons,
    configure,
    dataset_freshness,
    debt_counts,
    find_branch_parent,
    find_company,
    linked_companies,
    person_links,
)
from riskua.db.migrate import apply_pending, discover
from riskua.domain.models import (
    CompanyState,
    Country,
    DebtCategory,
    DebtGroup,
    Fact,
    FactKind,
    Person,
    PublisherKind,
    Source,
)
from riskua.facts.debts import debt_facts
from riskua.facts.identity import INACTIVE_STATES, identity_facts
from riskua.facts.ownership import ownership_facts

pytestmark = pytest.mark.db

CODE = "00032129"
INSERT_RUN = """
    INSERT INTO dataset_runs (dataset, status, started_at, finished_at, source_modified_at)
    VALUES (%s, %s, %s, %s, %s)
"""
INSERT_COMPANY = """
    INSERT INTO companies (record, edrpou, name, state, registered_on)
    VALUES (%s, %s, %s, %s, %s)
"""
COPY_DEBTS = """
    COPY debtor_records
        (edrpou, debtor_name, proceeding_number, category, enforcement_office, publisher)
    FROM STDIN
"""
INSERT_PERSON = """
    INSERT INTO company_persons
        (company_record, edrpou, role, name, code, position, country, share_percent, raw)
    VALUES (%(record)s, %(edrpou)s, %(role)s, %(name)s, %(code)s, %(position)s, %(country)s,
            %(share_percent)s, %(raw)s)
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


def add_companies(database_url: str, *companies: tuple, edrpou: str = CODE) -> None:
    """Записи ЄДР одного коду: (RECORD, STAN, дата реєстрації)."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        for record, state, registered_on in companies:
            values = (record, edrpou, f"ЗАПИС {record}", state, registered_on)
            conn.execute(INSERT_COMPANY, values)


def add_person(database_url: str, record: int, role: str, name: str | None, **fields) -> None:
    columns = dict.fromkeys(("code", "position", "country", "share_percent", "raw"))
    params = {**columns, **fields, "record": record, "edrpou": CODE, "role": role, "name": name}
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(INSERT_PERSON, params)


def run(database_url: str, call):
    """Виконує call(з'єднання) в асинхронному з'єднанні, як перевірка."""

    async def go():
        async with await psycopg.AsyncConnection.connect(database_url) as conn:
            return await call(conn)

    # Асинхронний psycopg не працює з ProactorEventLoop — типовим циклом Windows.
    return asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)


def freshness(database_url: str, dataset: str) -> Freshness:
    return run(database_url, lambda conn: dataset_freshness(conn, dataset))


def chosen(database_url: str, edrpou: str = CODE) -> CompanyRow | None:
    return run(database_url, lambda conn: find_company(conn, edrpou, INACTIVE_STATES))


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


def test_unknown_code_has_no_record(database):
    add_companies(database, (1, "зареєстровано", date(2010, 1, 1)))
    assert chosen(database, "99999999") is None


@pytest.mark.parametrize("inactive", ["припинено", "скасовано", "архівний"])
def test_active_record_beats_newer_inactive_one(database, inactive):
    add_companies(database, (1, "зареєстровано", date(2001, 1, 1)), (2, inactive, date(2020, 1, 1)))
    company = chosen(database)
    assert (company.record, company.other_records) == (1, 1)


@pytest.mark.parametrize(
    "active",
    [
        "в стані припинення",
        "порушено справу про банкрутство",
        "порушено справу про банкрутство (санація)",
        "зареєстровано, свідоцтво про державну реєстрацію недійсне",
    ],
)
def test_terminating_and_bankrupt_records_are_active(database, active):
    add_companies(database, (1, active, date(2001, 1, 1)), (2, "припинено", date(2020, 1, 1)))
    assert chosen(database).record == 1


def test_latest_registration_wins_among_terminated(database):
    add_companies(
        database,
        (1, "припинено", date(2010, 1, 1)),
        (2, "припинено", date(2015, 1, 1)),
        (3, "припинено", None),
    )
    company = chosen(database)
    assert (company.record, company.other_records) == (2, 2)


def test_latest_registration_wins_among_active(database):
    # 337 кодів мають кілька чинних записів (сервер, 21.12.2026).
    add_companies(
        database, (1, "зареєстровано", date(2015, 1, 1)), (2, "зареєстровано", date(2003, 1, 1))
    )
    assert chosen(database).record == 1


def test_equal_dates_larger_record_wins(database):
    add_companies(
        database, (5, "зареєстровано", date(2015, 1, 1)), (7, "зареєстровано", date(2015, 1, 1))
    )
    assert chosen(database).record == 7


def test_other_codes_are_not_counted(database):
    add_companies(database, (1, "зареєстровано", date(2010, 1, 1)))
    add_companies(database, (2, "зареєстровано", date(2010, 1, 1)), edrpou="11111111")
    assert chosen(database).other_records == 0


def test_persons_of_chosen_record_only(database):
    add_companies(database, (1, "зареєстровано", date(2010, 1, 1)), (2, "припинено", None))
    add_person(database, 1, "signer", "ІВАНЕНКО ІВАН", position="керівник")
    add_person(database, 2, "signer", "ПЕТРЕНКО ПЕТРО", position="керівник")

    async def call(conn):
        company = await find_company(conn, CODE, INACTIVE_STATES)
        return await company_persons(conn, company)

    persons = run(database, call)
    assert [(person.role, person.name) for person in persons] == [("signer", "ІВАНЕНКО ІВАН")]


def test_statement_timeout_is_two_seconds(database):
    async def call(conn):
        await configure(conn)
        cursor = await conn.execute("SHOW statement_timeout")
        return (await cursor.fetchone())[0]

    assert run(database, call) == "2s"


def test_company_in_database_gives_expected_facts(database):
    as_of = date(2026, 11, 10)
    add_companies(database, (1, "зареєстровано", date(2015, 3, 2)), (2, "припинено", None))
    add_person(database, 1, "signer", "ІВАНЕНКО ІВАН", position="керівник")
    add_person(database, 1, "founder", "ТОВ «ВЛАСНИК»", code="12345678", country="Білорусь")
    add_person(
        database, 1, "beneficiary", "ІВАНЕНКО ІВАН", country="Україна", share_percent=Decimal(100)
    )
    add_person(database, 1, "member", "ПЕТРЕНКО ПЕТРО", position="голова правління")

    async def call(conn):
        company = await find_company(conn, CODE, INACTIVE_STATES)
        persons = await company_persons(conn, company)
        return identity_facts(company, as_of) + ownership_facts(persons, as_of)

    assert run(database, call) == tuple(
        Fact(kind, value, Source.EDR, as_of)
        for kind, value in [
            (FactKind.NAME, "ЗАПИС 1"),
            (FactKind.STATE, CompanyState.REGISTERED),
            (FactKind.REGISTERED_ON, date(2015, 3, 2)),
            (FactKind.EDR_OTHER_RECORDS, 1),
            (FactKind.BENEFICIARY, Person("ІВАНЕНКО ІВАН", country=Country.UA, share_percent=100)),
            (FactKind.FOUNDER, Person("ТОВ «ВЛАСНИК»", code="12345678", country=Country.BY)),
            (FactKind.SIGNER, Person("ІВАНЕНКО ІВАН", position="керівник")),
        ]
    )


def add_proceedings(database_url: str, rows: list[tuple]) -> None:
    """Провадження одним COPY, як їх пише завантаження."""
    with (
        psycopg.connect(database_url, autocommit=True) as conn,
        conn.cursor() as cursor,
        cursor.copy(COPY_DEBTS) as copy,
    ):
        for values in rows:
            copy.write_row(values)


def test_thousand_proceedings_are_grouped_by_database(database):
    court, tax = "Господарський суд м. Києва", "ГУ ДПС у м. Києві"
    rows = [
        (
            CODE,
            "ТОВ «ПРИКЛАД»",
            str(number),
            "стягнення судового збору" if number % 4 == 0 else "стягнення коштів",
            "ВДВС",
            court if number % 2 else tax,
        )
        for number in range(1000)
    ]
    add_proceedings(database, [*rows, ("11111111", "ІНШЕ", "1", "стягнення коштів", "ВДВС", court)])
    groups = run(database, lambda conn: debt_counts(conn, CODE))
    assert {(group.category, group.publisher): group.count for group in groups} == {
        ("стягнення судового збору", tax): 250,
        ("стягнення коштів", tax): 250,
        ("стягнення коштів", court): 500,
    }
    facts = debt_facts(
        groups, "ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ «ПРИКЛАД»", date(2026, 11, 13)
    )
    assert [(fact.kind, fact.value) for fact in facts] == [
        (FactKind.ENFORCEMENT_TOTAL, 1000),
        (FactKind.ENFORCEMENT_BY_CATEGORY, DebtGroup(DebtCategory.OTHER, 750)),
        (FactKind.ENFORCEMENT_BY_CATEGORY, DebtGroup(DebtCategory.COURT_FEE, 250)),
        (FactKind.ENFORCEMENT_BY_PUBLISHER, DebtGroup(PublisherKind.COURT, 500)),
        (FactKind.ENFORCEMENT_BY_PUBLISHER, DebtGroup(PublisherKind.TAX, 500)),
    ]


def test_code_without_proceedings_has_no_groups(database):
    add_proceedings(database, [("11111111", "ІНШЕ", "1", "стягнення коштів", "ВДВС", "суд")])
    assert run(database, lambda conn: debt_counts(conn, CODE)) == ()


INSERT_AMCU = """
    INSERT INTO amcu_records
        (edrpou, subject_name, decision_number, decision_date, authority, court_name, as_of)
    VALUES (%s, 'ТОВ "ПРИКЛАД"', %s, %s, 'АМКУ', %s, '2026-12-04')
"""


def test_amcu_rows_newest_decision_first(database):
    with psycopg.connect(database, autocommit=True) as conn:
        conn.cursor().executemany(
            INSERT_AMCU,
            [
                (CODE, "7-р/к", date(2019, 7, 19), None),
                (CODE, "52/1-р/к", date(2025, 3, 4), "Господарський суд м. Києва"),
                (CODE, "52/1-р/к", date(2025, 3, 4), "Північний апеляційний господарський суд"),
                ("11111111", "1-р/к", date(2026, 1, 1), None),
            ],
        )
    rows = run(database, lambda conn: amcu_rows(conn, CODE))
    assert [(row.decision_number, row.decision_date) for row in rows] == [
        ("52/1-р/к", date(2025, 3, 4)),
        ("52/1-р/к", date(2025, 3, 4)),
        ("7-р/к", date(2019, 7, 19)),
    ]


INSERT_NOTICE = """
    INSERT INTO bankruptcy_notices
        (edrpou, notice_date, firm_name, notice_number, notice_type, case_number, court_name)
    VALUES (%s, %s, 'ТОВ "ПРИКЛАД"', %s, %s, %s, 'Господарський суд міста Києва')
"""


def test_bankruptcy_rows_are_grouped_by_case_and_type(database):
    auction = "Оголошення про проведення аукціону з продажу майна"
    opened = "Повідомлення про відкриття провадження у справі про банкрутство"
    notices = [(CODE, date(2016, 9, day), str(day), auction, "910/1/15") for day in (1, 2, 3)]
    notices += [
        (CODE, date(2015, 3, 2), "10", opened, "910/1/15"),
        (CODE, None, "11", opened, None),
        ("11111111", date(2026, 1, 1), "12", opened, "910/2/26"),
    ]
    with psycopg.connect(database, autocommit=True) as conn:
        conn.cursor().executemany(INSERT_NOTICE, notices)
    rows = run(database, lambda conn: bankruptcy_rows(conn, CODE))
    assert [(r.case_number, r.notice_type, r.count, r.first_on, r.last_on) for r in rows] == [
        ("910/1/15", auction, 3, date(2016, 9, 1), date(2016, 9, 3)),
        ("910/1/15", opened, 1, date(2015, 3, 2), date(2015, 3, 2)),
        (None, opened, 1, None, None),
    ]


INSERT_BRANCH = """
    INSERT INTO company_branches (company_record, edrpou, code, name) VALUES (%s, %s, %s, %s)
"""


def add_branch(database_url: str, record: int, edrpou: str, code: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(INSERT_BRANCH, (record, edrpou, code, f"ФІЛІЯ {code}"))


def test_branches_of_chosen_record_are_counted(database):
    add_companies(database, (1, "зареєстровано", date(2010, 1, 1)), (2, "припинено", None))
    add_branch(database, 1, CODE, "22222222")
    add_branch(database, 1, CODE, "33333333")
    add_branch(database, 2, CODE, "44444444")
    assert chosen(database).branches == 2


def test_branch_code_leads_to_active_parent(database):
    add_companies(database, (1, "припинено", date(2001, 1, 1)), (2, "зареєстровано", None))
    add_branch(database, 1, CODE, "22222222")
    add_branch(database, 2, CODE, "22222222")

    def parent(code: str):
        return run(database, lambda conn: find_branch_parent(conn, code, INACTIVE_STATES))

    assert parent("22222222") == BranchParentRow(CODE, "ЗАПИС 2")
    assert parent("99999999") is None


def add_person_to(database_url: str, record: int, edrpou: str, role: str, name: str) -> None:
    params = dict.fromkeys(("code", "position", "country", "share_percent", "raw"))
    params.update(record=record, edrpou=edrpou, role=role, name=name)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(INSERT_PERSON, params)


def test_person_links_ignore_case_and_own_company(database):
    add_companies(database, (1, "зареєстровано", date(2010, 1, 1)))
    add_companies(database, (2, "зареєстровано", None), edrpou="22222222")
    add_companies(database, (3, "припинено", None), (4, "зареєстровано", None), edrpou="33333333")
    add_companies(database, (5, "припинено", None), edrpou="44444444")
    add_person_to(database, 1, CODE, "signer", "Іваненко Іван")
    add_person_to(database, 2, "22222222", "founder", "ІВАНЕНКО ІВАН")
    add_person_to(database, 3, "33333333", "beneficiary", "іваненко іван")
    add_person_to(database, 4, "33333333", "signer", "Іваненко Іван")
    add_person_to(database, 5, "44444444", "member", "Іваненко Іван")  # член органу — не шукаємо
    rows = run(database, lambda conn: person_links(conn, ["ІВАНЕНКО ІВАН"], CODE))
    assert [(row.state, row.companies, row.total) for row in rows] == [
        (None, 2, True),
        ("зареєстровано", 2, False),
        ("припинено", 1, False),
    ]
    assert {row.name_key for row in rows} == {"ІВАНЕНКО ІВАН"}


def test_person_links_use_name_index(database):
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("SET enable_seqscan = off")
        plan = conn.execute(
            "EXPLAIN SELECT 1 FROM company_persons AS p WHERE upper(p.name) = ANY(%s) "
            "AND p.code IS NULL AND p.role IN ('signer', 'founder', 'beneficiary')",
            (["ІВАНЕНКО ІВАН"],),
        ).fetchall()
    assert "company_persons_name_idx" in " ".join(line for (line,) in plan)


def test_planner_knows_how_rare_names_are(database):
    """Без company_persons_name_stats оцінка — 200 рядків: по 0,5 % людей на кожен ПІБ."""
    names = [f"ОСОБА {number}" for number in range(2000)]
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO company_persons (company_record, edrpou, role, name) "
            "SELECT 1, %s, 'signer', unnest(%s::text[])",
            (CODE, names),
        )
        conn.execute("ANALYZE company_persons")
        plan = conn.execute(
            "EXPLAIN (FORMAT JSON) SELECT 1 FROM company_persons WHERE upper(name) = ANY(%s)",
            (names[:20],),
        ).fetchone()
    assert plan[0][0]["Plan"]["Plan Rows"] <= 40


def test_linked_companies_choose_active_record(database):
    add_companies(database, (1, "припинено", date(2001, 1, 1)), (2, "зареєстровано", None))
    rows = run(database, lambda conn: linked_companies(conn, [CODE, "99999999"], INACTIVE_STATES))
    assert [(row.edrpou, row.name, row.state) for row in rows] == [
        (CODE, "ЗАПИС 2", "зареєстровано")
    ]
