"""Запити перевірки: читання бази для збору фактів за ЄДРПОУ.

Функції приймають асинхронне з'єднання і повертають frozen-dataclass рядків, а не кортежі.
Пул з'єднань дає check_pool, а відкриває той, хто викликає: у тестах — тест, у 1.9 — бот
через usecases.
Дати — за київським часом, як clock.today(): від них рахуються «станом на» і застарілість.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import psycopg
from psycopg.rows import TupleRow, class_row
from psycopg_pool import AsyncConnectionPool

from riskua.clock import KYIV

type AsyncConnection = psycopg.AsyncConnection[TupleRow]
type Pool = AsyncConnectionPool[AsyncConnection]

# Помилка бази, зокрема statement_timeout і порожній пул (PoolTimeout): facts/ ловить її, не
# імпортуючи psycopg, і позначає групу «перевірити не вдалося».
DatabaseError = psycopg.Error
# Пул з'єднань бота — до 10 (правила, розділ 6).
POOL_MAX_SIZE = 10

# Запит до бази під час перевірки — до 2 с (правила, розділ 6): повільна таблиця робить
# «перевірити не вдалося» для своєї групи, а не тримає весь звіт.
SET_STATEMENT_TIMEOUT = "SET statement_timeout = '2s'"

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
# Кілька записів ЄДР за одним кодом (рішення 1 у docs/tasks/1.6.md): спершу чинний, далі —
# з найпізнішою датою реєстрації, за рівності — більший RECORD. Запис без стану чи дати — в
# кінці своєї групи. count(*) OVER () рахується до LIMIT: це всі записи коду.
COMPANY = """
    SELECT record, edrpou, name, short_name, legal_form, state, registered_on,
           authorized_capital, terminated_on, termination_started_on, termination_reason,
           bankruptcy_on, bankruptcy_state, tax_registered_on, tax_deregistered_on,
           creditor_claims_until, termination_cancelled_on, managing_body_code,
           managing_body_name, ssc_registered_on, ssc_deregistered_on,
           (SELECT count(*) FROM company_branches AS b
            WHERE b.company_record = companies.record) AS branches,
           count(*) OVER () - 1 AS other_records
    FROM companies
    WHERE edrpou = %(edrpou)s
    ORDER BY state <> ALL(%(inactive)s) DESC NULLS LAST, registered_on DESC NULLS LAST,
             record DESC
    LIMIT 1
"""
# Кода немає серед юросіб — можливо, це відокремлений підрозділ: головна юрособа вибирається
# так само, як запис коду (COMPANY).
BRANCH_PARENT = """
    SELECT c.edrpou, c.name
    FROM company_branches AS b JOIN companies AS c ON c.record = b.company_record
    WHERE b.code = %(edrpou)s
    ORDER BY c.state <> ALL(%(inactive)s) DESC NULLS LAST, c.registered_on DESC NULLS LAST,
             c.record DESC
    LIMIT 1
"""
# Інші компанії людей за ПІБ (крок Д4): індекс company_persons_name_idx — за upper(name) з
# тією самою умовою. Компанія, де людина є в кількох записах ЄДР, рахується в кожному їхньому
# стані; рядок GROUPING SETS без стану (total) — скільки всього різних кодів.
PERSON_LINKS = """
    SELECT upper(p.name) AS name_key, c.state, count(DISTINCT c.edrpou) AS companies,
           GROUPING(c.state) = 1 AS total
    FROM company_persons AS p JOIN companies AS c ON c.record = p.company_record
    WHERE upper(p.name) = ANY(%(keys)s) AND p.code IS NULL
      AND p.role IN ('signer', 'founder', 'beneficiary') AND c.edrpou <> %(edrpou)s
    GROUP BY GROUPING SETS ((upper(p.name), c.state), (upper(p.name)))
    ORDER BY name_key, total DESC, c.state NULLS LAST
"""
# Засновники-юрособи за кодом: запис вибирається так само, як у COMPANY.
LINKED_COMPANIES = """
    SELECT DISTINCT ON (edrpou) edrpou, name, state, terminated_on, bankruptcy_on
    FROM companies
    WHERE edrpou = ANY(%(codes)s)
    ORDER BY edrpou, state <> ALL(%(inactive)s) DESC NULLS LAST,
             registered_on DESC NULLS LAST, record DESC
"""
# Лише вибраний запис, а не всі записи коду: в іншого RECORD — інші засновники.
PERSONS = """
    SELECT role, name, code, position, country, share_percent, contribution, raw
    FROM company_persons
    WHERE edrpou = %(edrpou)s AND company_record = %(record)s
    ORDER BY role, name, raw
"""
# Проваджень буває до 9 290 на код, тож групує база, а не Python: на сервері 9 290 рядків
# дають 361 групу за 16 мс (123 мс, коли сторінок таблиці ще немає в пам'яті).
DEBTS = """
    SELECT category, publisher, debtor_name, count(*) AS count
    FROM debtor_records
    WHERE edrpou = %(edrpou)s
    GROUP BY category, publisher, debtor_name
"""
# Усі рішення коду: «за останні три роки» — умова правила (1.7), бо «сьогодні» живе в Case.
AMCU = """
    SELECT decision_number, decision_date, authority, subject_name, court_case, court_result,
           review_number, review_result
    FROM amcu_records
    WHERE edrpou = %(edrpou)s
    ORDER BY decision_date DESC, decision_number
"""
# Оголошень ДСА буває до 576 на код (переважно аукціони), тож групує база: справа, вид
# оголошення, суд і назва — з кількістю і першою та останньою датами.
BANKRUPTCY = """
    SELECT case_number, notice_type, court_name, firm_name, count(*) AS count,
           min(notice_date) AS first_on, max(notice_date) AS last_on
    FROM bankruptcy_notices
    WHERE edrpou = %(edrpou)s
    GROUP BY case_number, notice_type, court_name, firm_name
    ORDER BY case_number NULLS LAST, notice_type NULLS LAST, court_name NULLS LAST,
             firm_name NULLS LAST
"""


@dataclass(frozen=True, slots=True)
class Freshness:
    """Свіжість набору за журналом dataset_runs; None — такого завантаження ще не було.

    file_date — дата файла, з якого зараз таблиці: «станом на» у звіті.
    checked_on — день останньої вдалої перевірки джерела.
    """

    file_date: date | None
    checked_on: date | None


@dataclass(frozen=True, slots=True)
class CompanyRow:
    """Запис ЄДР, вибраний для звіту, і скільки ще записів має той самий код."""

    record: int
    edrpou: str
    name: str
    short_name: str | None
    legal_form: str | None
    state: str | None  # STAN, як у реєстрі
    registered_on: date | None
    authorized_capital: Decimal | None
    terminated_on: date | None
    termination_started_on: date | None
    termination_reason: str | None
    bankruptcy_on: date | None
    bankruptcy_state: str | None
    tax_registered_on: date | None
    tax_deregistered_on: date | None
    creditor_claims_until: date | None
    termination_cancelled_on: date | None
    managing_body_code: str | None  # як у реєстрі: буває й не код
    managing_body_name: str | None
    ssc_registered_on: date | None
    ssc_deregistered_on: date | None
    branches: int  # відокремлених підрозділів у записі
    other_records: int


@dataclass(frozen=True, slots=True)
class BranchParentRow:
    """Головна юрособа відокремленого підрозділу."""

    edrpou: str
    name: str


@dataclass(frozen=True, slots=True)
class PersonRow:
    """Особа запису ЄДР: сирий текст і те, що з нього розібрало завантаження."""

    role: str
    name: str | None  # None: бенефіціара не вказано, причина — у raw
    code: str | None
    position: str | None
    country: str | None  # як записано в реєстрі
    share_percent: Decimal | None
    contribution: Decimal | None
    raw: str | None


@dataclass(frozen=True, slots=True)
class PersonLinkRow:
    """Скільки інших компаній мають людину з таким ПІБ: у стані state або всього (total)."""

    name_key: str  # ПІБ великими літерами
    state: str | None  # STAN, як у реєстрі; None у рядку total
    companies: int
    total: bool


@dataclass(frozen=True, slots=True)
class LinkedCompanyRow:
    """Запис ЄДР пов'язаної юрособи (засновника) за її кодом."""

    edrpou: str
    name: str
    state: str | None
    terminated_on: date | None
    bankruptcy_on: date | None


@dataclass(frozen=True, slots=True)
class DebtCountRow:
    """Скільки відкритих проваджень мають ту саму категорію, видавця і назву боржника."""

    category: str | None
    publisher: str | None
    debtor_name: str | None
    count: int


@dataclass(frozen=True, slots=True)
class AmcuRow:
    """Рядок «Зведених відомостей» АМКУ: рішення, оскаржене в кількох судах, — кілька рядків."""

    decision_number: str | None
    decision_date: date
    authority: str | None
    subject_name: str | None
    court_case: str | None
    court_result: str | None
    review_number: str | None
    review_result: str | None


@dataclass(frozen=True, slots=True)
class BankruptcyRow:
    """Скільки оголошень ДСА мають ту саму справу, вид, суд і назву боржника; їхні дати."""

    case_number: str | None
    notice_type: str | None
    court_name: str | None
    firm_name: str | None
    count: int
    first_on: date | None
    last_on: date | None


def check_pool(url: str) -> Pool:
    """Пул з'єднань перевірки, ще не відкритий: async with check_pool(url) as pool."""
    return AsyncConnectionPool(url, max_size=POOL_MAX_SIZE, configure=configure, open=False)


async def configure(conn: AsyncConnection) -> None:
    """Готує з'єднання перевірки: межа часу на запит. Для пулу — його configure."""
    await conn.execute(SET_STATEMENT_TIMEOUT)
    await conn.commit()


def kyiv_date(moment: datetime | None) -> date | None:
    """День за київським часом для моменту з бази (timestamptz)."""
    return moment.astimezone(KYIV).date() if moment else None


async def dataset_freshness(conn: AsyncConnection, dataset: str) -> Freshness:
    """Свіжість набору: дата файла і день останньої вдалої перевірки джерела."""
    cursor = await conn.execute(FRESHNESS, {"dataset": dataset})
    row = await cursor.fetchone()
    file_moment, checked_moment = row if row else (None, None)
    return Freshness(kyiv_date(file_moment), kyiv_date(checked_moment))


async def find_company(
    conn: AsyncConnection, edrpou: str, inactive_states: Sequence[str]
) -> CompanyRow | None:
    """Запис ЄДР для звіту; None — кода немає в ЄДР.

    inactive_states — тексти STAN нечинних записів: відповідність текстів кодам живе в
    facts/identity.py, а не дублюється тут.
    """
    params = {"edrpou": edrpou, "inactive": list(inactive_states)}
    async with conn.cursor(row_factory=class_row(CompanyRow)) as cursor:
        await cursor.execute(COMPANY, params)
        return await cursor.fetchone()


async def find_branch_parent(
    conn: AsyncConnection, code: str, inactive_states: Sequence[str]
) -> BranchParentRow | None:
    """Головна юрособа, якщо код — відокремлений підрозділ; None — ні."""
    params = {"edrpou": code, "inactive": list(inactive_states)}
    async with conn.cursor(row_factory=class_row(BranchParentRow)) as cursor:
        await cursor.execute(BRANCH_PARENT, params)
        return await cursor.fetchone()


async def company_persons(conn: AsyncConnection, company: CompanyRow) -> tuple[PersonRow, ...]:
    """Особи вибраного запису ЄДР: засновники, бенефіціари, підписанти, зв'язки."""
    params = {"edrpou": company.edrpou, "record": company.record}
    async with conn.cursor(row_factory=class_row(PersonRow)) as cursor:
        await cursor.execute(PERSONS, params)
        return tuple(await cursor.fetchall())


async def debt_counts(conn: AsyncConnection, edrpou: str) -> tuple[DebtCountRow, ...]:
    """Відкриті провадження коду, згруповані базою; порожньо — проваджень немає."""
    async with conn.cursor(row_factory=class_row(DebtCountRow)) as cursor:
        await cursor.execute(DEBTS, {"edrpou": edrpou})
        return tuple(await cursor.fetchall())


async def amcu_rows(conn: AsyncConnection, edrpou: str) -> tuple[AmcuRow, ...]:
    """Рядки АМКУ коду, від найновішого рішення; порожньо — рішень немає."""
    async with conn.cursor(row_factory=class_row(AmcuRow)) as cursor:
        await cursor.execute(AMCU, {"edrpou": edrpou})
        return tuple(await cursor.fetchall())


async def bankruptcy_rows(conn: AsyncConnection, edrpou: str) -> tuple[BankruptcyRow, ...]:
    """Оголошення ДСА коду, згруповані базою; порожньо — справ про банкрутство немає."""
    async with conn.cursor(row_factory=class_row(BankruptcyRow)) as cursor:
        await cursor.execute(BANKRUPTCY, {"edrpou": edrpou})
        return tuple(await cursor.fetchall())


async def person_links(
    conn: AsyncConnection, keys: Sequence[str], edrpou: str
) -> tuple[PersonLinkRow, ...]:
    """Інші компанії людей за ПІБ (keys — великими літерами), крім самої edrpou."""
    async with conn.cursor(row_factory=class_row(PersonLinkRow)) as cursor:
        await cursor.execute(PERSON_LINKS, {"keys": list(keys), "edrpou": edrpou})
        return tuple(await cursor.fetchall())


async def linked_companies(
    conn: AsyncConnection, codes: Sequence[str], inactive_states: Sequence[str]
) -> tuple[LinkedCompanyRow, ...]:
    """Записи ЄДР за кодами пов'язаних юросіб; кода немає в ЄДР — рядка немає."""
    params = {"codes": list(codes), "inactive": list(inactive_states)}
    async with conn.cursor(row_factory=class_row(LinkedCompanyRow)) as cursor:
        await cursor.execute(LINKED_COMPANIES, params)
        return tuple(await cursor.fetchall())
