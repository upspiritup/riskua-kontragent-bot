"""Фінансова звітність Держстату -> факти групи activity: останній звіт за кожен рік.

Компанія може подати звіт кілька разів: виправлення приходить окремим файлом, а попередній
лишається в наборі (docs/sources/finstat.md, «Кілька звітів за рік»). Найновіший звіт — з
найпізнішим часом подання з імені файла, за рівності — з більшим номером документа (C_DOC_CNT),
далі — з пізнішою датою заповнення (D_FILL). Він же визначає, яку звітність компанія подала за
рік, якщо форм кілька. Повний комплект — два файли: реквізити й баланс беруться з останньої
ф. 1, результати — з останньої ф. 2.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime

from riskua.db.finstat import FinstatRow
from riskua.db.lookup import kyiv_date
from riskua.domain.finstat import FinancialReport, ReportForm
from riskua.domain.models import Fact, FactKind, Source

BALANCE = "S0100115"  # ф. 1 повного комплекту: реквізити й баланс
RESULTS = "S0100215"  # ф. 2 повного комплекту: фінансові результати
FORMS = {
    BALANCE: ReportForm.FULL,
    RESULTS: ReportForm.FULL,
    "S0110014": ReportForm.SMALL,
    "S0111007": ReportForm.MICRO,
}
NEVER = datetime.min.replace(tzinfo=UTC)


def newness(row: FinstatRow) -> tuple[datetime, int, date, str]:
    """Ключ «новіший звіт більший»: час подання, номер документа, дата заповнення.

    Ім'я файла — лише щоб звіти, однакові за цими полями, не залежали від порядку рядків.
    """
    number = row.document_number if row.document_number is not None else -1
    return row.filed_at or NEVER, number, row.filled_on or date.min, row.file_name


def latest(rows: Iterable[FinstatRow], form: str) -> FinstatRow | None:
    """Найновіший звіт форми; None — такої форми за рік не подано."""
    return max((row for row in rows if row.form == form), key=newness, default=None)


def year_report(rows: Sequence[FinstatRow]) -> FinancialReport:
    """Звіти одного року (хоча б один, лише чотирьох форм із FORMS) -> останній звіт."""
    newest = max(rows, key=newness)
    form = FORMS[newest.form]
    balance = results = newest
    if form == ReportForm.FULL:
        # Колонки, яких форма не має, у базі порожні: без ф. 1 чи ф. 2 вони й лишаються None.
        balance = latest(rows, BALANCE) or newest
        results = latest(rows, RESULTS) or newest
    return FinancialReport(
        year=newest.report_year,
        form=form,
        filed_on=kyiv_date(newest.filed_at),
        kved=balance.kved,
        kved_name=balance.kved_name,
        legal_form_code=balance.legal_form_code,
        address=balance.address,
        katottg=balance.katottg,
        employees=balance.employees,
        assets_start=balance.assets_start,
        assets_end=balance.assets_end,
        equity_start=balance.equity_start,
        equity_end=balance.equity_end,
        revenue=results.revenue,
        revenue_previous=results.revenue_previous,
        net_result=results.net_result,
        net_result_previous=results.net_result_previous,
    )


def finstat_facts(rows: Iterable[FinstatRow], as_of: date) -> tuple[Fact, ...]:
    """Факти FINANCIAL_REPORT: по одному на звітний рік, від найновішого року.

    Звітів немає — фактів немає. Таблиця має лише звіти, подані від 2026 року (docs/decisions.md,
    29.12.2026): року немає — звіт не подали або подали раніше, тож це не доказ «не подавали».
    """
    by_year: dict[int, list[FinstatRow]] = {}
    for row in rows:
        if row.form in FORMS:
            by_year.setdefault(row.report_year, []).append(row)
    return tuple(
        Fact(FactKind.FINANCIAL_REPORT, year_report(by_year[year]), Source.FINSTAT, as_of)
        for year in sorted(by_year, reverse=True)
    )
