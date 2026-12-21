"""Тести riskua/facts/ownership.py: країни в коди, рядки company_persons у факти."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from riskua.db.lookup import PersonRow
from riskua.domain.models import Country, Fact, FactKind, Person, Source
from riskua.facts.ownership import country_code, ownership_facts, person_fact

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
