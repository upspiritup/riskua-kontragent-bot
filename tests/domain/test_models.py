"""Тести riskua/domain/models.py: факт без дати, повнота груп, вибірка фактів і стан груп."""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal

import pytest

from riskua.domain.models import (
    FACT_GROUPS,
    Case,
    CheckState,
    Country,
    Coverage,
    Fact,
    FactKind,
    Group,
    Person,
    Source,
)

AS_OF = date(2026, 11, 10)
TODAY = date(2026, 12, 21)


def fact(kind: FactKind, value: object = "x") -> Fact:
    return Fact(kind, value, Source.EDR, AS_OF)


def covered(*states: tuple[Group, Source, CheckState]) -> Case:
    coverage = tuple(Coverage(group, source, state) for group, source, state in states)
    return Case("00032129", TODAY, coverage=coverage)


def test_fact_without_as_of_is_not_created():
    with pytest.raises(ValueError, match="as_of"):
        Fact(FactKind.NAME, "ТОВ «ПРИКЛАД»", Source.EDR, None)


def test_fact_without_source_is_not_created():
    with pytest.raises(ValueError, match="source"):
        Fact(FactKind.NAME, "ТОВ «ПРИКЛАД»", None, AS_OF)


def test_fact_keeps_composite_value():
    founder = Person("ТОВ «ВЛАСНИК»", code="12345678", country=Country.UA, contribution=Decimal(1))
    created = Fact(FactKind.FOUNDER, founder, Source.EDR, AS_OF, url="https://data.gov.ua/")
    assert created.value == founder
    assert created.url == "https://data.gov.ua/"


def test_fact_is_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        fact(FactKind.NAME).value = "інше"


def test_every_fact_kind_has_group():
    assert set(FACT_GROUPS) == set(FactKind)
    assert all(isinstance(group, Group) for group in FACT_GROUPS.values())


def test_of_returns_all_facts_of_kind_in_order():
    signers = (fact(FactKind.SIGNER, "А"), fact(FactKind.SIGNER, "Б"))
    case = Case("00032129", TODAY, facts=(signers[0], fact(FactKind.NAME), signers[1]))
    assert case.of(FactKind.SIGNER) == signers
    assert case.of(FactKind.FOUNDER) == ()


def test_first_returns_first_fact_or_none():
    case = Case("00032129", TODAY, facts=(fact(FactKind.NAME, "А"), fact(FactKind.NAME, "Б")))
    assert case.first(FactKind.NAME) == fact(FactKind.NAME, "А")
    assert case.first(FactKind.STATE) is None


def test_state_is_checked_when_every_source_is_checked():
    case = covered(
        (Group.SANCTIONS, Source.AMCU, CheckState.CHECKED),
        (Group.SANCTIONS, Source.SANCTIONS_NSDC, CheckState.CHECKED),
    )
    assert case.state(Group.SANCTIONS) == CheckState.CHECKED


def test_state_without_coverage_is_not_connected():
    case = covered((Group.IDENTITY, Source.EDR, CheckState.CHECKED))
    assert case.state(Group.WEBSITE) == CheckState.NOT_CONNECTED


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ((CheckState.CHECKED, CheckState.NOT_CONNECTED), CheckState.NOT_CONNECTED),
        ((CheckState.CHECKED, CheckState.STALE), CheckState.STALE),
        ((CheckState.STALE, CheckState.NOT_CONNECTED), CheckState.STALE),
        ((CheckState.NOT_CONNECTED, CheckState.UNAVAILABLE), CheckState.UNAVAILABLE),
        ((CheckState.STALE, CheckState.UNAVAILABLE), CheckState.UNAVAILABLE),
    ],
)
def test_state_of_group_with_two_sources_is_the_worst(states, expected):
    # Санкції: АМКУ перевірено, РНБО не підключено — «перевірити не вдалося» для групи.
    sources = (Source.AMCU, Source.SANCTIONS_NSDC)
    case = covered(
        *((Group.SANCTIONS, source, state) for source, state in zip(sources, states, strict=True))
    )
    assert case.state(Group.SANCTIONS) == expected


def test_state_ignores_other_groups():
    case = covered(
        (Group.IDENTITY, Source.EDR, CheckState.CHECKED),
        (Group.DEBTS, Source.DEBTORS, CheckState.UNAVAILABLE),
    )
    assert case.state(Group.IDENTITY) == CheckState.CHECKED
    assert case.state(Group.DEBTS) == CheckState.UNAVAILABLE
