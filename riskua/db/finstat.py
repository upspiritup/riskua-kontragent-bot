"""Запит перевірки до фінзвітності Держстату: усі подані звіти коду (крок Д5б).

Окремо від lookup.py, бо той майже досяг межі розміру файла; з'єднання — те саме, з пулу
check_pool. Останній звіт за рік вибирає facts/finstat.py, а не база: правило вибору може
змінитися, а сирі звіти лишаються в таблиці (docs/decisions.md, 29.12.2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from psycopg.rows import class_row

from riskua.db.lookup import AsyncConnection

# Звітів буває до 48 на код (29.12.2026), тож база віддає всі. Порядок — лише щоб рядки
# приходили однаково; найновіший звіт визначають факти.
REPORTS = """
    SELECT report_year, form, file_name, filed_at, document_number, filled_on, kved, kved_name,
           legal_form_code, address, katottg, employees, assets_start, assets_end,
           equity_start, equity_end, revenue, revenue_previous, net_result,
           net_result_previous
    FROM finstat_reports
    WHERE edrpou = %(edrpou)s
    ORDER BY report_year DESC, form, file_name
"""


@dataclass(frozen=True, slots=True)
class FinstatRow:
    """Поданий звіт однієї форми, як у finstat_reports (міграція 0009).

    Колонки, яких форма не має, порожні: у ф. 2 — адреса, працівники й баланс, у ф. 1 —
    результати. Суми — тисячі гривень, як у звіті.
    """

    report_year: int
    form: str  # S0100115, S0100215, S0110014 чи S0111007
    file_name: str
    filed_at: datetime | None  # час подання з імені файла
    document_number: int | None  # C_DOC_CNT
    filled_on: date | None  # D_FILL
    kved: str | None
    kved_name: str | None
    legal_form_code: str | None
    address: str | None
    katottg: str | None
    employees: Decimal | None
    assets_start: Decimal | None
    assets_end: Decimal | None
    equity_start: Decimal | None
    equity_end: Decimal | None
    revenue: Decimal | None
    revenue_previous: Decimal | None
    net_result: Decimal | None
    net_result_previous: Decimal | None


async def finstat_rows(conn: AsyncConnection, edrpou: str) -> tuple[FinstatRow, ...]:
    """Усі подані звіти коду за всі роки; порожньо — звітів у наборі немає."""
    async with conn.cursor(row_factory=class_row(FinstatRow)) as cursor:
        await cursor.execute(REPORTS, {"edrpou": edrpou})
        return tuple(await cursor.fetchall())
