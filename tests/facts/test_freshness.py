"""Тести riskua/facts/freshness.py: коли набір свіжий, застарів або ще не завантажений."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from riskua.db.lookup import Freshness
from riskua.domain.models import CheckState, Coverage, Group, Source
from riskua.facts.freshness import NEVER_LOADED, STALENESS, coverage

TODAY = date(2026, 12, 21)
# Найновіший файл боржників на data.gov.ua (docs/tasks/1.6.md): набір не застарів, поки ми
# щодня переконуємося, що новішого немає.
DEBTORS_FILE = date(2026, 11, 13)


def days_ago(days: int) -> date:
    return TODAY - timedelta(days=days)


def test_never_loaded_dataset_is_unavailable():
    result = coverage(Group.IDENTITY, Source.EDR, Freshness(None, None), TODAY)
    assert result == Coverage(
        Group.IDENTITY, Source.EDR, CheckState.UNAVAILABLE, None, NEVER_LOADED
    )


@pytest.mark.parametrize(
    ("source", "checked_days_ago", "expected"),
    [
        (Source.EDR, 14, CheckState.CHECKED),
        (Source.EDR, 15, CheckState.STALE),
        (Source.DEBTORS, 2, CheckState.CHECKED),
        (Source.DEBTORS, 3, CheckState.STALE),
        (Source.FINSTAT, 62, CheckState.CHECKED),
        (Source.FINSTAT, 63, CheckState.STALE),
    ],
)
def test_data_gov_ua_dataset_is_stale_by_last_successful_check(source, checked_days_ago, expected):
    freshness = Freshness(DEBTORS_FILE, days_ago(checked_days_ago))
    assert coverage(Group.DEBTS, source, freshness, TODAY).state == expected


def test_old_file_checked_today_is_not_stale():
    freshness = Freshness(DEBTORS_FILE, TODAY)
    result = coverage(Group.DEBTS, Source.DEBTORS, freshness, TODAY)
    assert result == Coverage(Group.DEBTS, Source.DEBTORS, CheckState.CHECKED, DEBTORS_FILE)


@pytest.mark.parametrize(
    ("file_days_ago", "expected"), [(62, CheckState.CHECKED), (63, CheckState.STALE)]
)
def test_amcu_is_stale_by_snapshot_date(file_days_ago, expected):
    # Знімок кладе власник: unchanged сьогодні не робить старий знімок свіжим.
    freshness = Freshness(days_ago(file_days_ago), TODAY)
    assert coverage(Group.SANCTIONS, Source.AMCU, freshness, TODAY).state == expected


def test_stale_dataset_still_shows_file_date():
    file_date = days_ago(40)
    result = coverage(Group.IDENTITY, Source.EDR, Freshness(file_date, days_ago(20)), TODAY)
    assert (result.state, result.as_of, result.reason) == (CheckState.STALE, file_date, None)


def test_every_dataset_source_has_staleness():
    # РНБО ще не підключено (docs/tasks/1.6.md, рішення 4): у нього стан not_connected.
    assert set(STALENESS) == set(Source) - {Source.SANCTIONS_NSDC, Source.COURT_CASES}
