"""Тести riskua/facts/identity.py: тексти STAN у коди, рядок companies у факти."""

from __future__ import annotations

import dataclasses
import logging
from datetime import date
from decimal import Decimal

import pytest

from riskua.db.lookup import BranchParentRow, CompanyRow
from riskua.domain.models import CompanyState, Fact, FactKind, Person, Source
from riskua.facts.identity import INACTIVE_STATES, STATE_CODES, company_state, identity_facts

AS_OF = date(2026, 11, 10)
EMPTY = CompanyRow(
    record=1,
    edrpou="00032129",
    name="ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ «ПРИКЛАД»",
    short_name=None,
    legal_form=None,
    state=None,
    registered_on=None,
    authorized_capital=None,
    terminated_on=None,
    termination_started_on=None,
    termination_reason=None,
    bankruptcy_on=None,
    bankruptcy_state=None,
    tax_registered_on=None,
    tax_deregistered_on=None,
    creditor_claims_until=None,
    termination_cancelled_on=None,
    managing_body_code=None,
    managing_body_name=None,
    ssc_registered_on=None,
    ssc_deregistered_on=None,
    branches=0,
    other_records=0,
)


def values(facts: tuple[Fact, ...]) -> dict[FactKind, object]:
    assert all((fact.source, fact.as_of) == (Source.EDR, AS_OF) for fact in facts)
    return {fact.kind: fact.value for fact in facts}


# Усі 8 текстів STAN повного ЄДР (сервер, 21.12.2026) і кількість записів із кожним.
@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("зареєстровано", CompanyState.REGISTERED),  # 1 400 718
        ("припинено", CompanyState.TERMINATED),  # 370 196
        ("в стані припинення", CompanyState.TERMINATING),  # 147 248
        (
            "зареєстровано, свідоцтво про державну реєстрацію недійсне",
            CompanyState.REGISTERED_CERTIFICATE_INVALID,
        ),  # 97 514
        ("скасовано", CompanyState.CANCELLED),  # 4 753
        ("порушено справу про банкрутство", CompanyState.BANKRUPTCY),  # 1 859
        ("архівний", CompanyState.ARCHIVED),  # 329
        ("порушено справу про банкрутство (санація)", CompanyState.BANKRUPTCY_SANATION),  # 163
    ],
)
def test_every_registry_state_has_code(text, code):
    assert company_state(text, "00032129") == code


def test_mapping_covers_every_known_state_exactly():
    assert len(STATE_CODES) == 8
    assert set(STATE_CODES.values()) == set(CompanyState) - {CompanyState.UNKNOWN}


def test_state_ignores_case_and_spaces():
    assert company_state("  Зареєстровано ", "00032129") == CompanyState.REGISTERED


def test_unknown_state_is_logged_with_code_only(caplog):
    with caplog.at_level(logging.WARNING, logger="riskua.facts.identity"):
        assert company_state("ліквідовано", "00032129") == CompanyState.UNKNOWN
    [record] = caplog.records
    assert (record.getMessage(), record.edrpou) == ("edr_unknown_state", "00032129")
    assert "ліквідовано" not in str(vars(record))


def test_inactive_states_are_terminated_cancelled_archived():
    # «В стані припинення» і банкрутство — чинні: юрособа ще існує.
    assert set(INACTIVE_STATES) == {"припинено", "скасовано", "архівний"}


def test_company_not_found_is_single_fact():
    assert identity_facts(None, AS_OF) == (
        Fact(FactKind.COMPANY_NOT_FOUND, True, Source.EDR, AS_OF),
    )


def test_full_record_gives_every_identity_fact():
    company = dataclasses.replace(
        EMPTY,
        short_name="ТОВ «ПРИКЛАД»",
        legal_form="ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ",
        state="порушено справу про банкрутство",
        registered_on=date(2015, 3, 2),
        authorized_capital=Decimal("1000.00"),
        terminated_on=date(2026, 6, 1),
        termination_started_on=date(2026, 1, 15),
        termination_reason="Судове рішення щодо припинення, не пов'язане з банкрутством",
        bankruptcy_on=date(2025, 9, 1),
        bankruptcy_state="порушено справу про банкрутство",
        tax_registered_on=date(2015, 3, 3),
        tax_deregistered_on=date(2026, 6, 2),
        creditor_claims_until=date(2026, 3, 15),
        termination_cancelled_on=date(2025, 1, 10),
        managing_body_code="00011122",
        managing_body_name="МІНІСТЕРСТВО ВИГАДАНИХ СПРАВ УКРАЇНИ",
        ssc_registered_on=date(2015, 3, 4),
        ssc_deregistered_on=date(2026, 6, 3),
        branches=12,
        other_records=2,
    )
    assert values(identity_facts(company, AS_OF)) == {
        FactKind.NAME: company.name,
        FactKind.SHORT_NAME: "ТОВ «ПРИКЛАД»",
        FactKind.LEGAL_FORM: "ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ",
        FactKind.STATE: CompanyState.BANKRUPTCY,
        FactKind.REGISTERED_ON: date(2015, 3, 2),
        FactKind.AUTHORIZED_CAPITAL: Decimal("1000.00"),
        FactKind.TERMINATED_ON: date(2026, 6, 1),
        FactKind.TERMINATION_STARTED_ON: date(2026, 1, 15),
        FactKind.TERMINATION_REASON: company.termination_reason,
        FactKind.BANKRUPTCY_ON: date(2025, 9, 1),
        FactKind.BANKRUPTCY_STATE: "порушено справу про банкрутство",
        FactKind.TAX_REGISTERED_ON: date(2015, 3, 3),
        FactKind.TAX_DEREGISTERED_ON: date(2026, 6, 2),
        FactKind.SSC_REGISTERED_ON: date(2015, 3, 4),
        FactKind.SSC_DEREGISTERED_ON: date(2026, 6, 3),
        FactKind.CREDITOR_CLAIMS_UNTIL: date(2026, 3, 15),
        FactKind.TERMINATION_CANCELLED_ON: date(2025, 1, 10),
        FactKind.MANAGING_BODY: Person("МІНІСТЕРСТВО ВИГАДАНИХ СПРАВ УКРАЇНИ", code="00011122"),
        FactKind.BRANCH_COUNT: 12,
        FactKind.EDR_OTHER_RECORDS: 2,
    }


def test_empty_fields_give_no_facts():
    # Немає інших записів коду — немає і факту edr_other_records.
    assert values(identity_facts(EMPTY, AS_OF)) == {FactKind.NAME: EMPTY.name}


def test_empty_name_gives_no_fact():
    # NAME у таблиці обов'язковий, тож завантаження пише порожній рядок, якщо назви немає.
    company = dataclasses.replace(EMPTY, name="", state="зареєстровано")
    assert values(identity_facts(company, AS_OF)) == {FactKind.STATE: CompanyState.REGISTERED}


def test_zero_capital_is_a_fact():
    company = dataclasses.replace(EMPTY, authorized_capital=Decimal("0.00"))
    assert values(identity_facts(company, AS_OF))[FactKind.AUTHORIZED_CAPITAL] == Decimal(0)


def test_branch_code_points_to_parent_company():
    parent = BranchParentRow(edrpou="01234567", name='ТОВ "ГОЛОВНА"')
    assert identity_facts(None, AS_OF, parent) == (
        Fact(FactKind.COMPANY_NOT_FOUND, True, Source.EDR, AS_OF),
        Fact(FactKind.BRANCH_OF, Person('ТОВ "ГОЛОВНА"', code="01234567"), Source.EDR, AS_OF),
    )


def test_managing_body_without_name_keeps_code():
    company = dataclasses.replace(EMPTY, managing_body_code="00011122")
    facts = values(identity_facts(company, AS_OF))
    assert facts[FactKind.MANAGING_BODY] == Person("00011122", code="00011122")
