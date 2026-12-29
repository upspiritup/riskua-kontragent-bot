"""Фінансовий звіт компанії за рік: значення факту FINANCIAL_REPORT (крок Д5б).

Окремо від models.py, бо той майже досяг межі розміру файла. Що й звідки — у
docs/sources/finstat.md; який звіт року вибрано — у facts/finstat.py. Лише стандартна бібліотека.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum


class ReportForm(StrEnum):
    """Яку звітність компанія подала за рік."""

    FULL = "full"  # повний комплект: ф. 1 «Баланс» і ф. 2 «Звіт про фінансові результати»
    SMALL = "small"  # форма малого підприємства (ф. 1-м і 2-м)
    MICRO = "micro"  # форма мікропідприємства (ф. 1-мс і 2-мс)


@dataclass(frozen=True, slots=True)
class FinancialReport:
    """Останній поданий звіт компанії за звітний рік.

    Суми — тисячі гривень, як у звіті: у повних формах цілі, у малих — з одним знаком після
    коми. Неправдоподібні значення (гривні замість тисяч, сотні тисяч працівників) — як є: як
    їх показувати, вирішує звіт. Повний комплект без ф. 2 не має результатів, без ф. 1 — адреси,
    працівників і балансу: тоді None.
    """

    year: int
    form: ReportForm
    filed_on: date | None  # день подання останнього файла звіту, за київським часом
    kved: str | None  # основний вид діяльності, як у звіті (99.99)
    kved_name: str | None
    legal_form_code: str | None  # код КОПФГ
    address: str | None
    katottg: str | None
    employees: Decimal | None  # середня кількість працівників
    assets_start: Decimal | None  # рядок 1300 «Баланс» на початок року
    assets_end: Decimal | None  # 1300 на кінець року
    equity_start: Decimal | None  # 1495 «Власний капітал» на початок року
    equity_end: Decimal | None  # 1495 на кінець року
    revenue: Decimal | None  # 2000 «Чистий дохід» за звітний рік
    revenue_previous: Decimal | None  # 2000 за попередній рік
    net_result: Decimal | None  # чистий прибуток (+) чи збиток (−) за звітний рік
    net_result_previous: Decimal | None  # те саме за попередній рік
