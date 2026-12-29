"""Справа за ЄДРПОУ: факти всіх груп і стан перевірки кожної.

Джерела читаються паралельно, кожне своїм з'єднанням із пулу. Помилка запиту до одного
(зокрема statement_timeout 2 с чи порожній пул) робить його групи «перевірити не вдалося», а
решта справи збирається (архітектура, незмінне правило 6). «Сьогодні» приходить параметром.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date

from riskua.db.finstat import FinstatRow, finstat_rows
from riskua.db.lookup import (
    AmcuRow,
    AsyncConnection,
    BankruptcyRow,
    BranchParentRow,
    CompanyRow,
    DatabaseError,
    DebtCountRow,
    Freshness,
    LinkedCompanyRow,
    PersonLinkRow,
    PersonRow,
    Pool,
    amcu_rows,
    bankruptcy_rows,
    company_persons,
    dataset_freshness,
    debt_counts,
    find_branch_parent,
    find_company,
    linked_companies,
    person_links,
)
from riskua.domain.models import Case, CheckState, Coverage, Fact, Group, Source
from riskua.facts.courts import COURT_CASES_COVERAGE, bankruptcy_facts
from riskua.facts.debts import debt_facts
from riskua.facts.finstat import finstat_facts
from riskua.facts.freshness import coverage
from riskua.facts.identity import INACTIVE_STATES, identity_facts
from riskua.facts.ownership import link_facts, link_targets, ownership_facts
from riskua.facts.sanctions import NSDC_COVERAGE, amcu_facts

log = logging.getLogger(__name__)

QUERY_FAILED = "query_failed"
# Зв'язки не прочиталися (зокрема statement_timeout): решта ЄДР є, а група ownership — «не
# вдалося», бо інших компаній людей ми не бачили.
LINKS_FAILED = "links_query_failed"


@dataclass(frozen=True, slots=True)
class EdrRows:
    """Що прочитано з ЄДР: вибраний запис і його особи.

    Запису немає — головна юрособа, якщо код належить її відокремленому підрозділу.
    """

    company: CompanyRow | None
    persons: tuple[PersonRow, ...]
    parent: BranchParentRow | None = None
    people: tuple[PersonLinkRow, ...] = ()  # інші компанії людей за ПІБ
    founders: tuple[LinkedCompanyRow, ...] = ()  # засновники-юрособи за кодом
    links_failed: bool = False


async def read_edr(conn: AsyncConnection, edrpou: str) -> tuple[Freshness, EdrRows]:
    freshness = await dataset_freshness(conn, Source.EDR)
    company = await find_company(conn, edrpou, INACTIVE_STATES)
    if company is None:
        parent = await find_branch_parent(conn, edrpou, INACTIVE_STATES)
        return freshness, EdrRows(None, (), parent)
    persons = await company_persons(conn, company)
    keys, codes = link_targets(persons)
    try:
        people = await person_links(conn, keys, edrpou) if keys else ()
        founders = await linked_companies(conn, codes, INACTIVE_STATES) if codes else ()
    except DatabaseError:
        log.warning("check_links_failed", extra={"edrpou": edrpou}, exc_info=True)
        return freshness, EdrRows(company, persons, links_failed=True)
    return freshness, EdrRows(company, persons, people=people, founders=founders)


async def read_debts(
    conn: AsyncConnection, edrpou: str
) -> tuple[Freshness, tuple[DebtCountRow, ...]]:
    return await dataset_freshness(conn, Source.DEBTORS), await debt_counts(conn, edrpou)


async def read_amcu(conn: AsyncConnection, edrpou: str) -> tuple[Freshness, tuple[AmcuRow, ...]]:
    return await dataset_freshness(conn, Source.AMCU), await amcu_rows(conn, edrpou)


async def read_bankruptcy(
    conn: AsyncConnection, edrpou: str
) -> tuple[Freshness, tuple[BankruptcyRow, ...]]:
    return await dataset_freshness(conn, Source.BANKRUPTCY), await bankruptcy_rows(conn, edrpou)


async def read_finstat(
    conn: AsyncConnection, edrpou: str
) -> tuple[Freshness, tuple[FinstatRow, ...]]:
    return await dataset_freshness(conn, Source.FINSTAT), await finstat_rows(conn, edrpou)


async def guarded[T](
    pool: Pool, read: Callable[[AsyncConnection, str], Awaitable[T]], edrpou: str
) -> T | None:
    """Результат читання або None, якщо база не відповіла: тоді групи — «не вдалося»."""
    try:
        async with pool.connection() as conn:
            return await read(conn, edrpou)
    except DatabaseError:
        # Лише код і назва кроку (правила, розділ 11); текст помилки — для адміна.
        extra = {"edrpou": edrpou, "step": read.__name__}
        log.warning("check_query_failed", extra=extra, exc_info=True)
        return None


def part[R](
    result: tuple[Freshness, R] | None,
    source: Source,
    groups: tuple[Group, ...],
    today: date,
    build: Callable[[R, date], tuple[Fact, ...]],
) -> tuple[tuple[Fact, ...], list[Coverage]]:
    """Факти й стан груп одного джерела. Набір не вантажили чи база не відповіла — фактів немає."""
    if result is None:
        failed = CheckState.UNAVAILABLE
        return (), [Coverage(group, source, failed, reason=QUERY_FAILED) for group in groups]
    freshness, rows = result
    states = [coverage(group, source, freshness, today) for group in groups]
    if freshness.file_date is None:
        return (), states
    return build(rows, freshness.file_date), states


def edr_facts(rows: EdrRows, as_of: date) -> tuple[Fact, ...]:
    identity = identity_facts(rows.company, as_of, rows.parent)
    links = link_facts(rows.persons, rows.people, rows.founders, as_of)
    return identity + ownership_facts(rows.persons, as_of) + links


def links_coverage(edr: tuple[Freshness, EdrRows] | None) -> tuple[Coverage, ...]:
    """Стан ownership за зв'язками: лише коли їх не вдалося прочитати."""
    if edr is None or not edr[1].links_failed:
        return ()
    failed = CheckState.UNAVAILABLE
    return (Coverage(Group.OWNERSHIP, Source.EDR, failed, reason=LINKS_FAILED),)


async def collect_case(pool: Pool, edrpou: str, today: date) -> Case:
    """Усі факти й стан груп для коду ЄДРПОУ (8 цифр)."""
    edr, debts, amcu, bankruptcy, finstat = await asyncio.gather(
        guarded(pool, read_edr, edrpou),
        guarded(pool, read_debts, edrpou),
        guarded(pool, read_amcu, edrpou),
        guarded(pool, read_bankruptcy, edrpou),
        guarded(pool, read_finstat, edrpou),
    )
    # Назви з боржників, АМКУ і ДСА порівнюються з ЄДР; кода в ЄДР немає — не порівнюються.
    edr_name = edr[1].company.name if edr and edr[1].company else None
    parts = (
        part(edr, Source.EDR, (Group.IDENTITY, Group.OWNERSHIP), today, edr_facts),
        part(
            debts,
            Source.DEBTORS,
            (Group.DEBTS,),
            today,
            lambda rows, as_of: debt_facts(rows, edr_name, as_of),
        ),
        part(
            amcu,
            Source.AMCU,
            (Group.SANCTIONS,),
            today,
            lambda rows, as_of: amcu_facts(rows, edr_name, as_of),
        ),
        part(
            bankruptcy,
            Source.BANKRUPTCY,
            (Group.COURTS,),
            today,
            lambda rows, as_of: bankruptcy_facts(rows, edr_name, as_of),
        ),
        part(finstat, Source.FINSTAT, (Group.ACTIVITY,), today, finstat_facts),
    )
    facts = tuple(fact for found, _ in parts for fact in found)
    states = (
        *(state for _, found in parts for state in found),
        NSDC_COVERAGE,
        COURT_CASES_COVERAGE,
        *links_coverage(edr),
    )
    return Case(edrpou, today, facts, states)
