"""Тести riskua/http/gate.py: проміжок між стартами запитів і запобіжник."""

from __future__ import annotations

import asyncio

from riskua.http.gate import HostGate
from riskua.http.limits import HostLimit

SLOW = HostLimit(concurrent=1, per_second=1.0)
FAST = HostLimit(concurrent=2, per_second=4.0)


def take_slots(gate: HostGate, count: int) -> None:
    async def scenario() -> None:
        for _ in range(count):
            async with gate.slot():
                pass

    asyncio.run(scenario())


def test_first_request_does_not_wait(clock):
    take_slots(HostGate(SLOW, clock.timer), 1)
    assert clock.sleeps == []


def test_requests_are_spaced_by_rate(clock):
    take_slots(HostGate(FAST, clock.timer), 3)
    assert clock.sleeps == [0.25, 0.25]


def test_pause_counts_time_already_passed(clock):
    gate = HostGate(SLOW, clock.timer)
    take_slots(gate, 1)
    clock.now += 0.75
    take_slots(gate, 1)
    assert clock.sleeps == [0.25]


def test_breaker_stays_closed_below_five_failures(clock):
    gate = HostGate(SLOW, clock.timer)
    for _ in range(4):
        gate.record_failure()
    assert not gate.is_open


def test_breaker_opens_on_fifth_failure_for_ten_minutes(clock):
    gate = HostGate(SLOW, clock.timer)
    for _ in range(5):
        gate.record_failure()
    assert gate.is_open
    clock.now += 599.9
    assert gate.is_open
    clock.now += 0.1
    assert not gate.is_open


def test_first_failure_after_cooldown_opens_breaker_again(clock):
    gate = HostGate(SLOW, clock.timer)
    for _ in range(5):
        gate.record_failure()
    clock.now += 600
    gate.record_failure()
    assert gate.is_open


def test_success_resets_failures(clock):
    gate = HostGate(SLOW, clock.timer)
    for _ in range(4):
        gate.record_failure()
    gate.record_success()
    for _ in range(4):
        gate.record_failure()
    assert not gate.is_open
