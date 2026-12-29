"""Тести riskua/http/limits.py: таблиця лімітів і цифри з правил, розділ 5.

Цифри тут повторено навмисно: змінити їх можна лише разом із docs/project-rules.md
окремим комітом (правила, розділ 10), і цей тест про це нагадає.
"""

from __future__ import annotations

from riskua.http import limits
from riskua.http.limits import DEFAULT_LIMIT, HostLimit, limit_for


def test_unknown_host_gets_the_most_careful_limit():
    assert limit_for("data.gov.ua") == DEFAULT_LIMIT == HostLimit(concurrent=1, per_second=1.0)


def test_prozorro_hosts_get_their_own_limit():
    prozorro = HostLimit(concurrent=2, per_second=3.0)
    assert limit_for("public.api.openprocurement.org") == prozorro
    assert limit_for("Prozorro.gov.ua") == prozorro


def test_numbers_match_project_rules():
    assert (limits.CONNECT_TIMEOUT, limits.LIVE_READ_TIMEOUT) == (5.0, 15.0)
    assert limits.DOWNLOAD_READ_TIMEOUT == 60.0
    assert limits.SLOW_DOWNLOAD_READ_TIMEOUT == 600.0
    assert limits.RETRY_DELAYS == (1.0, 2.0, 4.0)
    assert limits.RETRY_JITTER == 0.5
    assert limits.RETRY_AFTER_LIMIT == 60.0
    assert (limits.BREAKER_FAILURES, limits.BREAKER_COOLDOWN) == (5, 600.0)
