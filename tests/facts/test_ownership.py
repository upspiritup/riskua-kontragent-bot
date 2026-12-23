"""Тести riskua/facts/ownership.py: країни в коди, рядки company_persons у факти, зв'язки."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from riskua.db.lookup import LinkedCompanyRow, PersonLinkRow, PersonRow
from riskua.domain.models import (
    CompanyState,
    Country,
    Fact,
    FactKind,
    LinkedCompany,
    Person,
    PersonCompanies,
    Source,
)
from riskua.facts.ownership import (
    MAX_LINKED_NAMES,
    country_code,
    link_facts,
    link_targets,
    name_key,
    ownership_facts,
    person_companies,
    person_fact,
)

AS_OF = date(2026, 11, 10)


def row(role: str, name: str | None, **fields: object) -> PersonRow:
    columns = dict.fromkeys(("code", "position", "country", "share_percent", "contribution"))
    return PersonRow(role=role, name=name, **{**columns, "raw": None, **fields})


def fact(kind: FactKind, value: object) -> Fact:
    return Fact(kind, value, Source.EDR, AS_OF)


# Точні написання з company_persons.country (сервер, 21.12.2026).
@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Україна", Country.UA),
        ("Російська Федерація", Country.RU),  # 13 569
        ("Білорусь", Country.BY),  # 3 446
        ("Сербія, Російська Федерація", Country.RU),  # 4
        ("Ізраїль, Білорусь", Country.BY),  # 1
        ("Білорусь, Україна", Country.BY),  # 1: громадянство Білорусі важить більше
        ("Кіпр", Country.OTHER),
        ("Ізраїль, Україна", Country.OTHER),  # «X, Україна» — є інше громадянство
        ("  УКРАЇНА ", Country.UA),
        ("російська федерація", Country.RU),
        (None, Country.UNKNOWN),  # 832 544 рядки: старі записи без громадянства
        ("", Country.UNKNOWN),
        (" , ", Country.UNKNOWN),
    ],
)
def test_country_code(text, code):
    assert country_code(text) == code


def test_signer():
    signer = row("signer", "ІВАНЕНКО ІВАН ІВАНОВИЧ", position="керівник")
    expected = Person("ІВАНЕНКО ІВАН ІВАНОВИЧ", position="керівник")
    assert person_fact(signer, AS_OF) == fact(FactKind.SIGNER, expected)


def test_founder_legal_entity():
    founder = row(
        "founder",
        "ТОВ «ВЛАСНИК»",
        code="12345678",
        country="Російська Федерація",
        contribution=Decimal("1000.00"),
    )
    expected = Person(
        "ТОВ «ВЛАСНИК»", code="12345678", country=Country.RU, contribution=Decimal("1000.00")
    )
    assert person_fact(founder, AS_OF) == fact(FactKind.FOUNDER, expected)


def test_founder_without_country_is_unknown():
    founder = row("founder", "ПЕТРЕНКО ПЕТРО ПЕТРОВИЧ", contribution=Decimal("500.00"))
    assert person_fact(founder, AS_OF).value.country == Country.UNKNOWN


def test_beneficiary():
    beneficiary = row("beneficiary", "ІВАНЕНКО ІВАН", country="Україна", share_percent=Decimal(100))
    expected = Person("ІВАНЕНКО ІВАН", country=Country.UA, share_percent=Decimal(100))
    assert person_fact(beneficiary, AS_OF) == fact(FactKind.BENEFICIARY, expected)


def test_beneficiary_absent_keeps_reason_without_label():
    raw = (
        "причина відсутності: Відсутні фізичні особи, які відповідають статусу кінцевого "
        "бенефіціарного власника"
    )
    reason = raw.removeprefix("причина відсутності: ")
    assert person_fact(row("beneficiary", None, raw=raw), AS_OF) == fact(
        FactKind.BENEFICIARY_ABSENT, reason
    )


def test_beneficiary_absent_without_text():
    assert person_fact(row("beneficiary", None), AS_OF) == fact(FactKind.BENEFICIARY_ABSENT, None)


@pytest.mark.parametrize(
    ("role", "kind"), [("predecessor", FactKind.PREDECESSOR), ("assignee", FactKind.ASSIGNEE)]
)
def test_links_have_name_and_code(role, kind):
    link = row(role, "ДП «ПОПЕРЕДНИК»", code="87654321")
    assert person_fact(link, AS_OF) == fact(kind, Person("ДП «ПОПЕРЕДНИК»", code="87654321"))


def test_members_are_not_facts():
    assert person_fact(row("member", "ІВАНЕНКО ІВАН", position="голова правління"), AS_OF) is None


def test_nameless_founder_is_skipped():
    assert person_fact(row("founder", None, raw="; ; розмір частки - 1,00 грн."), AS_OF) is None


def test_ownership_facts_keep_row_order():
    rows = [
        row("signer", "А", position="керівник"),
        row("member", "Б", position="член"),
        row("founder", "В", country="Білорусь"),
    ]
    assert [(f.kind, f.value.name) for f in ownership_facts(rows, AS_OF)] == [
        (FactKind.SIGNER, "А"),
        (FactKind.FOUNDER, "В"),
    ]


# Зв'язки (крок Д4).


def link(key: str, state: str | None, companies: int) -> PersonLinkRow:
    return PersonLinkRow(key, state, companies, total=state is None)


def test_name_key_is_upper_case_without_extra_spaces():
    assert name_key("  Іваненко   Іван  Іванович ") == "ІВАНЕНКО ІВАН ІВАНОВИЧ"


def test_targets_signers_first_then_beneficiaries_and_founders():
    rows = [
        row("founder", "Засновник Один"),
        row("founder", 'ТОВ "ХОЛДИНГ"', code="87654321"),
        row("beneficiary", "Бенефіціар Два"),
        row("beneficiary", None),  # бенефіціара не вказано
        row("signer", "КЕРІВНИК ТРИ"),
        row("signer", "Засновник Один"),  # та сама людина — один пошук
        row("member", "ЧЛЕН ОРГАНУ"),
        row("assignee", 'ТОВ "НАСТУПНИК"', code="45678901"),
    ]
    keys, codes = link_targets(rows)
    assert keys == ("КЕРІВНИК ТРИ", "ЗАСНОВНИК ОДИН", "БЕНЕФІЦІАР ДВА")
    assert codes == ("87654321",)


def test_targets_are_capped():
    rows = [row("founder", f"ЗАСНОВНИК {number}") for number in range(MAX_LINKED_NAMES + 5)]
    keys, _ = link_targets(rows)
    assert len(keys) == MAX_LINKED_NAMES
    assert keys[0] == "ЗАСНОВНИК 0"


def test_person_companies_by_state_class():
    rows = [
        link("ІВАНЕНКО ІВАН", None, 9),
        link("ІВАНЕНКО ІВАН", "зареєстровано", 4),
        link("ІВАНЕНКО ІВАН", "зареєстровано, свідоцтво про державну реєстрацію недійсне", 1),
        link("ІВАНЕНКО ІВАН", "в стані припинення", 1),
        link("ІВАНЕНКО ІВАН", "припинено", 2),
        link("ІВАНЕНКО ІВАН", "скасовано", 1),
        link("ІВАНЕНКО ІВАН", "порушено справу про банкрутство (санація)", 1),
        link("ІВАНЕНКО ІВАН", "невідомий стан", 1),
    ]
    assert person_companies("Іваненко Іван", rows) == PersonCompanies(
        name="Іваненко Іван",
        companies=9,
        active=5,
        terminating=1,
        terminated=3,
        bankrupt=1,
    )


def test_link_facts_keep_registry_spelling_and_founder_state():
    persons = [row("signer", "Іваненко Іван"), row("founder", 'ТОВ "Х"', code="87654321")]
    people = [link("ІВАНЕНКО ІВАН", None, 1), link("ІВАНЕНКО ІВАН", "припинено", 1)]
    founders = [
        LinkedCompanyRow("87654321", 'ТОВ "Х"', "припинено", date(2020, 1, 12), None),
        LinkedCompanyRow("11111111", 'ТОВ "Y"', None, None, None),
    ]
    assert link_facts(persons, people, founders, AS_OF) == (
        Fact(
            FactKind.PERSON_COMPANIES,
            PersonCompanies("Іваненко Іван", 1, 0, 0, 1, 0),
            Source.EDR,
            AS_OF,
        ),
        Fact(
            FactKind.FOUNDER_COMPANY,
            LinkedCompany("87654321", 'ТОВ "Х"', CompanyState.TERMINATED, date(2020, 1, 12), None),
            Source.EDR,
            AS_OF,
        ),
        Fact(
            FactKind.FOUNDER_COMPANY,
            LinkedCompany("11111111", 'ТОВ "Y"', CompanyState.UNKNOWN, None, None),
            Source.EDR,
            AS_OF,
        ),
    )


def test_no_links_no_facts():
    assert link_facts([row("signer", "Іваненко Іван")], [], [], AS_OF) == ()
