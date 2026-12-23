"""Тести riskua/facts/courts.py: оголошення ДСА -> справи про банкрутство."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from riskua.db.lookup import BankruptcyRow
from riskua.domain.models import BankruptcyCase, BankruptcyStage, FactKind, Source
from riskua.facts.courts import bankruptcy_case, bankruptcy_facts, stage_of

AS_OF = date(2026, 12, 23)
EDR_NAME = 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПРИКЛАД"'
COURT = "Господарський суд міста Києва"
OPENED = "Повідомлення про відкриття провадження у справі про банкрутство"
SANATION = "Повідомлення про введення процедури санації"
LIQUIDATION = "Повідомлення про визнання боржника банкрутом і відкриття ліквідаційної процедури"
AUCTION = "Оголошення про проведення аукціону з продажу майна"
AUCTION_RESULT = "Повідомлення про результати проведення аукціону з продажу майна"
MEETING = "Оголошення про проведення загальних зборів кредиторів"


def row(
    notice_type: str, first_on: date | None, last_on: date | None = None, **changes: object
) -> BankruptcyRow:
    """Група оголошень справи 910/1/15; changes — інші поля BankruptcyRow."""
    base = BankruptcyRow(
        "910/1/15", notice_type, COURT, 'ТОВ "ПРИКЛАД"', 1, first_on, last_on or first_on
    )
    return replace(base, **changes)


@pytest.mark.parametrize(
    ("notice_type", "expected"),
    [
        (OPENED, BankruptcyStage.OPENED),
        (SANATION, BankruptcyStage.SANATION),
        (
            "Повідомлення про прийняття до розгляду заяви про затвердження плану санації до "
            "відкриття провадження у справі про банкрутство",
            BankruptcyStage.SANATION,
        ),
        (LIQUIDATION, BankruptcyStage.LIQUIDATION),
        (
            "Повідомлення про відкриття процедури превентивної реструктуризації",
            BankruptcyStage.PREVENTIVE,
        ),
        (
            "Повідомлення про затвердження плану превентивної реструктуризації",
            BankruptcyStage.PREVENTIVE,
        ),
        (f"  {LIQUIDATION.upper()}  ", BankruptcyStage.LIQUIDATION),
        (AUCTION, None),
        (MEETING, None),
        ("Оголошення про відкриття провадження у справі про неплатоспроможність", None),
        (None, None),
    ],
)
def test_stage_of(notice_type, expected):
    assert stage_of(notice_type) == expected


def test_case_takes_stage_from_newest_stage_notice():
    case = bankruptcy_case(
        [
            row(OPENED, date(2015, 3, 2)),
            row(LIQUIDATION, date(2016, 5, 10)),
            row(AUCTION, date(2016, 9, 1), date(2018, 2, 1), count=12),
            row(AUCTION_RESULT, date(2016, 10, 1), date(2018, 3, 1), count=10),
            row(MEETING, date(2019, 1, 15)),
        ]
    )
    assert case == BankruptcyCase(
        number="910/1/15",
        court=COURT,
        stage=BankruptcyStage.LIQUIDATION,
        stage_on=date(2016, 5, 10),
        first_notice_on=date(2015, 3, 2),
        last_notice_on=date(2019, 1, 15),
        notices=25,
        auctions=22,
    )


def test_later_sanation_beats_earlier_liquidation():
    case = bankruptcy_case([row(LIQUIDATION, date(2020, 1, 1)), row(SANATION, date(2021, 1, 1))])
    assert (case.stage, case.stage_on) == (BankruptcyStage.SANATION, date(2021, 1, 1))


def test_same_day_takes_later_stage_of_procedure():
    case = bankruptcy_case([row(LIQUIDATION, date(2020, 1, 1)), row(OPENED, date(2020, 1, 1))])
    assert case.stage == BankruptcyStage.LIQUIDATION


def test_only_auctions_give_no_stage():
    case = bankruptcy_case([row(AUCTION, date(2024, 2, 1), count=3)])
    assert (case.stage, case.stage_on, case.auctions) == (None, None, 3)


def test_stage_notice_without_date_still_counts():
    case = bankruptcy_case([row(OPENED, None)])
    assert (case.stage, case.stage_on) == (BankruptcyStage.OPENED, None)
    assert (case.first_notice_on, case.last_notice_on) == (None, None)


def test_most_frequent_court_wins_and_ties_are_stable():
    rows = [
        row(OPENED, date(2020, 1, 1), court_name="Б суд"),
        row(LIQUIDATION, date(2021, 1, 1), court_name="А суд"),
        row(AUCTION, date(2022, 1, 1), court_name=None, count=5),
    ]
    assert bankruptcy_case(rows).court == "А суд"
    assert bankruptcy_case(list(reversed(rows))).court == "А суд"


def test_facts_newest_case_first():
    rows = [
        row(LIQUIDATION, date(2016, 5, 10), case_number="910/1/15"),
        row(OPENED, date(2026, 11, 2), case_number="910/9/26"),
        row(OPENED, date(2012, 1, 1), case_number=None),
    ]
    facts = bankruptcy_facts(rows, EDR_NAME, AS_OF)
    assert [fact.value.number for fact in facts] == ["910/9/26", "910/1/15", None]
    assert {(fact.kind, fact.source, fact.as_of) for fact in facts} == {
        (FactKind.BANKRUPTCY_CASE, Source.BANKRUPTCY, AS_OF)
    }


def test_no_notices_no_facts():
    assert bankruptcy_facts([], EDR_NAME, AS_OF) == ()


def test_other_name_is_a_possible_mismatch():
    rows = [
        row(OPENED, date(2020, 1, 1), firm_name='ТОВ "ЗОВСІМ ІНША НАЗВА"', count=3),
        row(LIQUIDATION, date(2021, 1, 1), firm_name='ТОВ "ПРИКЛАД"'),
    ]
    facts = bankruptcy_facts(rows, EDR_NAME, AS_OF)
    [mismatch] = [fact for fact in facts if fact.kind == FactKind.BANKRUPTCY_NAME_MISMATCH]
    assert mismatch.value == 'ТОВ "ЗОВСІМ ІНША НАЗВА"'


def test_same_name_or_no_edr_record_gives_no_mismatch():
    rows = [row(OPENED, date(2020, 1, 1), firm_name='ТОВ "ПРИКЛАД"')]
    assert not any(
        fact.kind == FactKind.BANKRUPTCY_NAME_MISMATCH
        for fact in bankruptcy_facts(rows, EDR_NAME, AS_OF)
    )
    other = [row(OPENED, date(2020, 1, 1), firm_name='ТОВ "ІНША"')]
    assert len(bankruptcy_facts(other, None, AS_OF)) == 1
