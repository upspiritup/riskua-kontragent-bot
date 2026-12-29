"""Тести riskua/db/person_key.py: очищення ПІБ і відбиток із ключем."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from riskua.db.person_key import normalize_name, person_key

SECRET = bytes.fromhex("ab" * 32)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Приклад  Петро\tПетрович ", "ПРИКЛАД ПЕТРО ПЕТРОВИЧ"),
        # Латинські двійники кириличних літер: «І» і «О» тут латинські.
        ("Iванов Oлег Петрович", "ІВАНОВ ОЛЕГ ПЕТРОВИЧ"),
        ("Мар'яненко Ольга Петрівна", "МАРЯНЕНКО ОЛЬГА ПЕТРІВНА"),
        ("Марʼяненко Ольга Петрівна", "МАРЯНЕНКО ОЛЬГА ПЕТРІВНА"),
        ("Мар’яненко Ольга Петрівна", "МАРЯНЕНКО ОЛЬГА ПЕТРІВНА"),
        ("Мар`яненко Ольга Петрівна", "МАРЯНЕНКО ОЛЬГА ПЕТРІВНА"),
        ("Приклад-Зразок Ґанна Їжаківна", "ПРИКЛАД-ЗРАЗОК ҐАННА ЇЖАКІВНА"),
    ],
)
def test_normalize_name(name, expected):
    assert normalize_name(name) == expected


def test_same_person_written_differently_has_one_key():
    keys = {
        person_key(SECRET, name)
        for name in (
            "Мар'яненко Ольга Петрівна",
            "МАРʼЯНЕНКО  ОЛЬГА ПЕТРІВНА",
            "марʼяненко ольга петрівна",
        )
    }
    assert len(keys) == 1


def test_key_is_hmac_sha256_of_clean_name():
    expected = hmac.new(SECRET, "ПРИКЛАД ПЕТРО ПЕТРОВИЧ".encode(), hashlib.sha256).hexdigest()
    assert person_key(SECRET, "Приклад Петро Петрович") == expected


def test_key_depends_on_secret():
    other = bytes.fromhex("cd" * 32)
    assert person_key(SECRET, "Приклад Петро Петрович") != person_key(
        other, "Приклад Петро Петрович"
    )


@pytest.mark.parametrize("name", ["", "Приклад", "Приклад Петро"])
def test_name_without_three_words_has_no_key(name):
    assert person_key(SECRET, name) is None
