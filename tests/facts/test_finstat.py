"""Тести riskua/facts/finstat.py: звіти Держстату -> останній звіт за рік."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

from riskua.db.finstat import FinstatRow
from riskua.domain.finstat import FinancialReport, ReportForm
from riskua.domain.models import FactKind, Source
from riskua.facts.finstat import BALANCE, RESULTS, finstat_facts, year_report

AS_OF = date(2026, 12, 17)
SMALL = "S0110014"
MICRO = "S0111007"
# Колонки, яких форма не має: у ф. 1 — результати, у ф. 2 — усе, крім КВЕД і КАТОТТГ.
RESULT_COLUMNS = ("revenue", "revenue_previous", "net_result", "net_result_previous")
NOT_IN_RESULTS = (
    "kved_name",
    "legal_form_code",
    "address",
    "employees",
    "assets_start",
    "assets_end",
    "equity_start",
    "equity_end",
)


def row(form: str, filed: str, **changes: object) -> FinstatRow:
    """Звіт за 2025 рік, поданий filed (UTC, «рррр-мм-дд гг:хх»); changes — інші поля."""
    filed_at = datetime.fromisoformat(filed).replace(tzinfo=UTC)
    base = FinstatRow(
        report_year=2025,
        form=form,
        file_name=f"00032129_{form}_{filed}.xml",
        filed_at=filed_at,
        document_number=1,
        filled_on=filed_at.date(),
        kved="46.90",
        kved_name="Неспеціалізована оптова торгівля",
        legal_form_code="240",
        address="м. Київ, вул. Прикладна, 1",
        katottg="UA80000000000093317",
        employees=Decimal(12),
        assets_start=Decimal("1000.5"),
        assets_end=Decimal("1200.0"),
        equity_start=Decimal(300),
        equity_end=Decimal(350),
        revenue=Decimal("4100.2"),
        revenue_previous=Decimal(3900),
        net_result=Decimal("-50.4"),
        net_result_previous=Decimal(20),
    )
    if form == BALANCE:
        changes = dict.fromkeys(RESULT_COLUMNS) | changes
    if form == RESULTS:
        changes = dict.fromkeys(NOT_IN_RESULTS) | changes
    return replace(base, **changes)


def test_small_report_becomes_fact():
    [fact] = finstat_facts([row(SMALL, "2026-02-10 09:00")], AS_OF)
    assert (fact.kind, fact.source, fact.as_of) == (
        FactKind.FINANCIAL_REPORT,
        Source.FINSTAT,
        AS_OF,
    )
    assert fact.value == FinancialReport(
        year=2025,
        form=ReportForm.SMALL,
        filed_on=date(2026, 2, 10),
        kved="46.90",
        kved_name="Неспеціалізована оптова торгівля",
        legal_form_code="240",
        address="м. Київ, вул. Прикладна, 1",
        katottg="UA80000000000093317",
        employees=Decimal(12),
        assets_start=Decimal("1000.5"),
        assets_end=Decimal("1200.0"),
        equity_start=Decimal(300),
        equity_end=Decimal(350),
        revenue=Decimal("4100.2"),
        revenue_previous=Decimal(3900),
        net_result=Decimal("-50.4"),
        net_result_previous=Decimal(20),
    )


def test_no_reports_no_facts():
    assert finstat_facts([], AS_OF) == ()


def test_correction_filed_later_wins():
    # Як у Нафтогазу: другий звіт ф. 1 через два місяці з іншими активами.
    first = row(BALANCE, "2026-02-27 10:00", assets_end=Decimal(633154249))
    second = row(BALANCE, "2026-04-30 10:00", assets_end=Decimal(615616662))
    report = year_report([second, first])
    assert (report.assets_end, report.filed_on) == (Decimal(615616662), date(2026, 4, 30))
    assert year_report([first, second]) == report


def test_same_filing_time_larger_document_number_wins():
    reports = [
        row(MICRO, "2026-03-01 12:00", document_number=5, employees=Decimal(5)),
        row(MICRO, "2026-03-01 12:00", document_number=1001, employees=Decimal(7)),
    ]
    assert year_report(reports).employees == Decimal(7)


def test_then_later_fill_date_wins():
    reports = [
        row(MICRO, "2026-03-01 12:00", filled_on=date(2026, 3, 1), employees=Decimal(5)),
        row(MICRO, "2026-03-01 12:00", filled_on=date(2026, 2, 28), employees=Decimal(7)),
    ]
    assert year_report(reports).employees == Decimal(5)


def test_filing_time_beats_document_number():
    # C_DOC_CNT — номер документа в періоді, а не версії: у пізнішого звіту він буває менший.
    reports = [
        row(SMALL, "2026-02-10 09:00", document_number=2, employees=Decimal(5)),
        row(SMALL, "2026-05-10 09:00", document_number=1, employees=Decimal(7)),
    ]
    assert year_report(reports).employees == Decimal(7)


def test_full_set_takes_balance_and_results_from_latest_of_each_form():
    report = year_report(
        [
            row(BALANCE, "2026-02-20 09:00", assets_end=Decimal(900)),
            row(BALANCE, "2026-02-25 09:00", assets_end=Decimal(1000)),
            row(RESULTS, "2026-02-25 09:05", revenue=Decimal(5000)),
            row(RESULTS, "2026-04-02 09:00", revenue=Decimal(5100)),
        ]
    )
    assert (report.form, report.filed_on) == (ReportForm.FULL, date(2026, 4, 2))
    assert (report.assets_end, report.address, report.revenue) == (
        Decimal(1000),
        "м. Київ, вул. Прикладна, 1",
        Decimal(5100),
    )


def test_balance_without_results_has_no_results():
    report = year_report([row(BALANCE, "2026-02-25 09:00")])
    assert report.form == ReportForm.FULL
    assert report.assets_end == Decimal("1200.0")
    assert (report.revenue, report.net_result) == (None, None)


def test_results_without_balance_keep_kved():
    report = year_report([row(RESULTS, "2026-02-25 09:00")])
    assert report.form == ReportForm.FULL
    assert (report.kved, report.katottg, report.revenue) == (
        "46.90",
        "UA80000000000093317",
        Decimal("4100.2"),
    )
    assert (report.address, report.employees, report.assets_end) == (None, None, None)


def test_newest_filing_decides_the_form():
    small = row(SMALL, "2026-02-10 09:00")
    full = [row(BALANCE, "2026-03-10 09:00"), row(RESULTS, "2026-03-10 09:01")]
    assert year_report([small, *full]).form == ReportForm.FULL
    later_micro = row(MICRO, "2026-05-01 09:00", employees=Decimal(1))
    report = year_report([small, *full, later_micro])
    assert (report.form, report.employees) == (ReportForm.MICRO, Decimal(1))


def test_filing_day_is_kyiv_day():
    report = year_report([row(SMALL, "2026-02-27 22:30")])
    assert report.filed_on == date(2026, 2, 28)


def test_each_year_is_a_fact_newest_first():
    reports = [
        row(SMALL, "2025-03-01 09:00", report_year=2024),
        row(SMALL, "2026-03-01 09:00"),
        row(SMALL, "2024-03-01 09:00", report_year=2023),
    ]
    years = [fact.value.year for fact in finstat_facts(reports, AS_OF)]
    assert years == [2025, 2024, 2023]


def test_other_forms_are_ignored():
    reports = [row("S0100311", "2026-05-01 09:00"), row(SMALL, "2026-02-10 09:00")]
    [fact] = finstat_facts(reports, AS_OF)
    assert fact.value.form == ReportForm.SMALL
    assert finstat_facts([row("S0100311", "2026-05-01 09:00")], AS_OF) == ()
