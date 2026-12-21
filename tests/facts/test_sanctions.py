"""Тести riskua/facts/sanctions.py: рішення АМКУ у факти, «можливо скасоване», РНБО.

Тексти судів і переглядів — справжні значення з amcu_records на сервері (21.12.2026), без
назв компаній; номери рішень і назви компаній вигадані.
"""

from __future__ import annotations

from datetime import date

import pytest

from riskua.db.lookup import AmcuRow
from riskua.domain.models import AmcuDecision, CheckState, Fact, FactKind, Group, Source
from riskua.facts.sanctions import NSDC_COVERAGE, amcu_facts, overturned

AS_OF = date(2026, 12, 4)


def row(number: str = "52/1-р/к", decided_on: date = date(2025, 3, 4), **fields) -> AmcuRow:
    columns = dict.fromkeys(("court_case", "court_result", "review_number", "review_result"), None)
    values = {"authority": "АМКУ", "subject_name": 'ТОВ "ПРИКЛАД"', **columns, **fields}
    return AmcuRow(decision_number=number, decision_date=decided_on, **values)


@pytest.mark.parametrize(
    "text",
    [
        "2. Скасовано рішення місцевого господарського суду повністю або частково і прийнято нове "
        "рішення. 1. Про задоволення позову повністю та визнання недійсними пунктів рішення "
        "органу Комітету, якими визнано вчинення порушення;",
        "1. РішенняТВ визнано частково недійсним",
    ],
)
def test_overturned(text):
    assert overturned(text)


@pytest.mark.parametrize(
    "text",
    [
        "Про відмову у задоволенні позову",
        "залишено рішення органу Комітету без змін",
        "2. Залишено рішення місцевого господарського суду без змін, а скаргу Позивача "
        "(суб’єкта господарювання) без задоволення 1. Про відмову у задоволенні позову",
        # Остання інстанція — на боці Комітету, хоч перша визнала пункти недійсними.
        "3. Залишено касаційну скаргу Позивача без задоволення, а судове рішення суду "
        "апеляційної інстанції - без змін 2. скасовано рішення місцевого господарського суду "
        "повністю і прийнято нове рішення: про відмову у задоволені позову 1.про задоволення "
        "позову частково та визнання та визнання недійсними пунктів рішення органу Комітету",
        "Позовну заяву залишено без розгляду",
        "Рішення органу Комітету залишено без змін",
        "16.01.2025",
        "",
        None,
    ],
)
def test_not_overturned(text):
    assert not overturned(text)


def test_rule_is_conservative_by_owner_choice():
    # Варіант A: «відмов» поруч зі скасуванням робить рішення чинним, навіть коли відмовили
    # Комітету. Таке рішення лишається на балі, а звіт показує, що його оскаржували.
    assert not overturned(
        "Про відмову в задоволенні апеляційної скарги Комітету на рішення, яким позов "
        "задоволено та визнано недійсним рішення Комітету"
    )


def test_past_tense_cancelled_is_not_enough():
    # Основа «скасува» (специфікація, варіант A): «скасовано» в цих текстах найчастіше про
    # рішення нижчого суду, а не Комітету.
    assert not overturned("2.рішення І інстанції скасовано, апеляційну скаргу задоволено")


def test_decision_with_two_courts_is_one_fact():
    rows = [
        row(court_case="924/1/20", court_result="Про відмову у задоволенні позову"),
        row(number="№ 52/1-р/к"),  # той самий номер, записаний інакше; другого суду не вказано
    ]
    expected = AmcuDecision("52/1-р/к", date(2025, 3, 4), "АМКУ", appealed=True, overturned=False)
    assert amcu_facts(rows, 'ТОВ "ПРИКЛАД"', AS_OF) == (
        Fact(FactKind.AMCU_DECISION, expected, Source.AMCU, AS_OF),
    )


def test_every_decision_is_a_fact_in_row_order():
    rows = [
        row("10-р/к", date(2026, 5, 1)),
        row(
            "7-р/к",
            date(2019, 7, 19),
            review_number="3-рп",
            review_result="Рішення визнано недійсним",
        ),
    ]
    decisions = [fact.value for fact in amcu_facts(rows, None, AS_OF)]
    assert [(d.number, d.appealed, d.overturned) for d in decisions] == [
        ("10-р/к", False, False),
        ("7-р/к", True, True),
    ]


def test_subject_name_unlike_edr_is_possible_match():
    rows = [row(subject_name='ТОВ "КОРОНА-СЕРВІС"')]
    facts = amcu_facts(rows, "МІНІСТЕРСТВО ЕНЕРГЕТИКИ УКРАЇНИ", AS_OF)
    assert facts[-1] == Fact(FactKind.AMCU_NAME_MISMATCH, 'ТОВ "КОРОНА-СЕРВІС"', Source.AMCU, AS_OF)


def test_similar_subject_name_and_missing_edr_give_no_mismatch():
    rows = [row(subject_name='ТОВ "ПРИКЛАД"')]
    edr_name = 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПРИКЛАД"'
    assert [fact.kind for fact in amcu_facts(rows, edr_name, AS_OF)] == [FactKind.AMCU_DECISION]
    assert [fact.kind for fact in amcu_facts(rows, None, AS_OF)] == [FactKind.AMCU_DECISION]


def test_nsdc_is_not_connected():
    assert (NSDC_COVERAGE.group, NSDC_COVERAGE.source) == (Group.SANCTIONS, Source.SANCTIONS_NSDC)
    assert (NSDC_COVERAGE.state, NSDC_COVERAGE.reason) == (
        CheckState.NOT_CONNECTED,
        "source_not_connected",
    )
