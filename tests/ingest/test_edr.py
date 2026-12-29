"""Тести riskua/ingest/edr.py: розбір UO.xml на синтетичному зразку, без бази й мережі."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from riskua.ingest import edr
from riskua.ingest.edr import (
    BRANCHES,
    COMPANIES,
    PERSONS,
    parse_amount,
    parse_archive,
    parse_date,
    parse_person,
    parse_xml,
)

SAMPLE = Path(__file__).parents[1] / "fixtures" / "edr" / "UO_sample.xml"


def rows_of(table: str, rows: list) -> list[dict]:
    tables = {COMPANIES.name: COMPANIES, PERSONS.name: PERSONS, BRANCHES.name: BRANCHES}
    columns = tables[table].columns
    return [dict(zip(columns, values, strict=True)) for name, values in rows if name == table]


@pytest.fixture(scope="module")
def rows() -> list:
    with SAMPLE.open("rb") as stream:
        return list(parse_xml(stream))


@pytest.fixture(scope="module")
def companies(rows) -> dict[int, dict]:
    return {company["record"]: company for company in rows_of(COMPANIES.name, rows)}


@pytest.fixture(scope="module")
def persons(rows) -> list[dict]:
    return rows_of(PERSONS.name, rows)


def zipped(tmp_path: Path, members: dict[str, bytes]) -> Path:
    path = tmp_path / "UO.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return path


def test_record_without_code_is_skipped(companies):
    assert sorted(companies) == [1001, 1002, 1003]


def test_company_fields_are_parsed(companies):
    company = companies[1001]
    assert company["edrpou"] == "01234567"
    assert company["name"] == 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ТЕСТОВИЙ ПРИКЛАД"'
    assert company["short_name"] == 'ТОВ "ТЕСТОВИЙ ПРИКЛАД"'
    assert company["legal_form"] == "Товариство з обмеженою відповідальністю"
    assert company["state"] == "зареєстровано"
    assert company["registered_on"] == date(2015, 3, 5)
    assert company["authorized_capital"] == Decimal("10000000.00")
    assert company["terminated_on"] is None


def test_latest_tax_registration_of_company_not_branch(companies):
    company = companies[1001]
    assert company["tax_registered_on"] == date(2015, 3, 6)
    assert company["tax_deregistered_on"] is None
    assert companies[1002]["tax_registered_on"] is None


def test_termination_and_bankruptcy(companies):
    started, ended = companies[1002], companies[1003]
    assert started["state"] == "в стані припинення"
    assert started["termination_started_on"] == date(2024, 5, 20)
    assert started["termination_reason"].startswith("Рішення засновників")
    assert ended["terminated_on"] == date(2020, 1, 12)
    assert ended["terminated_info"].endswith("банкрутом")
    assert ended["bankruptcy_on"] == date(2018, 6, 1)
    assert ended["bankruptcy_state"] == "порушено справу про банкрутство"


def test_short_code_is_padded_and_bad_capital_is_none(companies):
    assert companies[1003]["edrpou"] == "00004567"
    assert companies[1003]["authorized_capital"] is None


def test_persons_by_role(persons):
    roles = [(person["company_record"], person["role"]) for person in persons]
    assert roles == [
        (1001, "founder"),
        (1001, "founder"),
        (1001, "beneficiary"),
        (1001, "signer"),
        (1001, "signer"),
        (1002, "beneficiary"),
        (1002, "assignee"),
        (1003, "member"),
        (1003, "predecessor"),
    ]
    assert all(person["edrpou"] for person in persons)


def test_founders_and_links(persons):
    person, company = (p for p in persons if p["role"] == "founder")
    assert (person["name"], person["code"], person["country"]) == (
        "ВИГАДАНЕНКО ІВАН ІВАНОВИЧ",
        None,
        "Україна",
    )
    assert person["contribution"] == Decimal("6000.00")
    assert (company["code"], company["country"], company["contribution"]) == (
        "87654321",
        "Україна",
        Decimal("10000000.00"),
    )
    links = {p["role"]: (p["name"], p["code"], p["raw"]) for p in persons if p["raw"] is None}
    assert links == {
        "assignee": ('ТОВ "НАСТУПНИК"', "45678901", None),
        "predecessor": ('ВАТ "ПОПЕРЕДНИК"', "00567890", None),
    }


def test_beneficiaries_in_sample(persons):
    known, absent = (p for p in persons if p["role"] == "beneficiary")
    assert (known["country"], known["share_percent"]) == ("Україна", Decimal("60"))
    assert (absent["name"], absent["share_percent"]) == (None, None)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "ПРИКЛАД П. П.; громадянство: Польща; Прямий вирішальний вплив; відсоток частки - 25.5",
            ("ПРИКЛАД П. П.", None, None, "Польща", Decimal("25.5"), None),
        ),
        (
            "ПРИКЛАД П.; громадянство: Україна; Непрямий вирішальний вплив;"
            " відсоток частки (непрямий вплив) - 99,99",
            ("ПРИКЛАД П.", None, None, "Україна", Decimal("99.99"), None),
        ),
        (
            "причина відсутності: Відсутні фізичні особи, які відповідають статусу",
            (None, None, None, None, None, None),
        ),
    ],
)
def test_parse_person_beneficiary(raw, expected):
    assert parse_person("beneficiary", raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "ПРИКЛАД П. П.; громадянство: Україна; розмір частки - 1000,00 грн.",
            ("ПРИКЛАД П. П.", None, None, "Україна", None, Decimal("1000.00")),
        ),
        (
            'ТОВ "ПРИКЛАД"; 01234567; резиденство: Кіпр; розмір частки - 0,50 грн.',
            ('ТОВ "ПРИКЛАД"', "01234567", None, "Кіпр", None, Decimal("0.50")),
        ),
        (
            'ТОВ "ПРИКЛАД"; 01234567; резиденство: Україна',
            ('ТОВ "ПРИКЛАД"', "01234567", None, "Україна", None, None),
        ),
        ("ПРИКЛАД П.; громадянство: Україна", ("ПРИКЛАД П.", None, None, "Україна", None, None)),
    ],
)
def test_parse_person_founder(raw, expected):
    assert parse_person("founder", raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        # Усі форми запису керівника (docs/research/data-overview.md, «Як записано керівників»).
        "ПРИКЛАД П. П. - керівник",
        "ПРИКЛАД П. П.; 31.10.2014 - керівник",
        "ПРИКЛАД П. П.; - керівник",
        "ПРИКЛАД П. П.; (з обмеженнями - згідно зі статутом) - керівник",
        "ПРИКЛАД П. П.; 31.10.2014; (з обмеженнями) - керівник",
    ],
)
def test_parse_person_signer_name_has_no_date_or_restriction(raw):
    assert parse_person("signer", raw)[:3] == ("ПРИКЛАД П. П.", None, "керівник")


def test_parse_person_signer_without_role_keeps_name_only():
    assert parse_person("signer", "ПРИКЛАД П. П.; 31.10.2014")[:3] == ("ПРИКЛАД П. П.", None, None)


def test_parse_person_signer_and_member():
    assert parse_person("signer", "ТЕСТ-ТЕСТЕНКО А. - керівник")[:3] == (
        "ТЕСТ-ТЕСТЕНКО А.",
        None,
        "керівник",
    )
    assert parse_person("signer", "БЕЗ РОЛІ")[:3] == ("БЕЗ РОЛІ", None, None)
    assert parse_person("member", "ЧЛЕН А.; член наглядової ради")[2] == "член наглядової ради"
    assert parse_person("member", "ЛИШЕ ІМ'Я")[2] is None


def test_founder_code_is_not_taken_from_tax_number_or_sum():
    person = parse_person("founder", "ОСОБА; 1234567890; розмір частки - 12345678,00 грн.")
    assert person[1] is None
    assert person[5] == Decimal("12345678.00")


def test_parse_date_and_amount_edge_cases():
    assert parse_date("31.02.2020; 1") is None
    assert parse_date(None) is None
    assert parse_amount("1 234,5") == Decimal("1234.5")
    assert parse_amount("1,2,3") is None
    assert parse_amount("") is None


def test_small_chunks_give_same_rows(monkeypatch, rows):
    monkeypatch.setattr(edr, "CHUNK_BYTES", 7)
    with SAMPLE.open("rb") as stream:
        assert list(parse_xml(stream)) == rows


def test_archive_is_read_without_unpacking(tmp_path, rows):
    path = zipped(tmp_path, {"UO.xml": SAMPLE.read_bytes()})
    assert list(parse_archive(path)) == rows


def test_archive_without_single_xml_is_rejected(tmp_path):
    path = zipped(tmp_path, {"readme.txt": b"-"})
    with pytest.raises(ValueError, match="one XML"):
        list(parse_archive(path))


def test_broken_xml_raises():
    with pytest.raises(edr.expat.ExpatError):
        list(parse_xml(io.BytesIO(b"<DATA><SUBJECT><RECORD>1</DATA>")))


def test_branches_of_company(rows):
    assert [tuple(branch.values()) for branch in rows_of(BRANCHES.name, rows)] == [
        (1001, "01234567", "23456789", "ФІЛІЯ ТЕСТОВОГО ПРИКЛАДУ", date(2016, 1, 1)),
        (1001, "01234567", "02345678", "ПРЕДСТАВНИЦТВО ТЕСТОВОГО ПРИКЛАДУ", date(2017, 2, 2)),
    ]


def test_social_contribution_registration_is_separate_from_tax(companies):
    company = companies[1001]
    assert (company["ssc_registered_on"], company["ssc_deregistered_on"]) == (
        date(2015, 3, 7),
        date(2020, 1, 1),
    )
    assert companies[1002]["ssc_registered_on"] is None


def test_termination_details_and_managing_body(companies):
    assert companies[1001]["termination_cancelled_on"] == date(2017, 6, 15)
    assert companies[1002]["creditor_claims_until"] == date(2024, 7, 20)
    managing = companies[1003]
    assert (managing["managing_body_code"], managing["managing_body_name"]) == (
        "00011122",
        "МІНІСТЕРСТВО ВИГАДАНИХ СПРАВ УКРАЇНИ",
    )
    assert companies[1001]["managing_body_name"] is None
