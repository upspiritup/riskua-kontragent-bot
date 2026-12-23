"""Тести riskua/ingest/bankruptcy.py: розбір оголошень ДСА на синтетичному зразку."""

from __future__ import annotations

import io
import logging
from datetime import date
from pathlib import Path

import pytest

from riskua.ingest.bankruptcy import (
    BANKRUPTCY,
    NOTICES,
    clean,
    parse_csv,
    parse_date,
    parse_file,
)

SAMPLE = Path(__file__).parents[1] / "fixtures" / "bankruptcy" / "bankruptcy_sample.csv"
HEADER = '"number"\t"date"\t"type"\t"firm_edrpou"\t"firm_name"\t"case_number"\t"court_name"'


def sample_lines() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(SAMPLE.read_bytes()), encoding="utf-8", newline="")


def as_dicts(rows: list) -> list[dict]:
    assert {table for table, _ in rows} <= {NOTICES.name}
    return [dict(zip(NOTICES.columns, values, strict=True)) for _, values in rows]


@pytest.fixture(scope="module")
def notices() -> list[dict]:
    return as_dicts(list(parse_csv(sample_lines())))


def test_only_legal_entities_are_kept(notices):
    codes = [notice["edrpou"] for notice in notices]
    assert codes == [
        "01234567",
        "01234567",
        "01234567",
        "07654321",
        "33333333",
        "44444444",
        "123456789",
        "55555555",
    ]


def test_people_never_reach_the_table(notices):
    # Ні фізособи з податковим номером, ні рядка без коду чи з назвою замість коду.
    names = [notice["firm_name"] or "" for notice in notices]
    assert not any("ВИГАДАНЕНКО" in name or "КОДУ" in name for name in names)


def test_fields_of_a_notice(notices):
    first = notices[0]
    assert first == {
        "edrpou": "01234567",
        "notice_date": date(2026, 12, 1),
        "firm_name": 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ТЕСТОВИЙ ПРИКЛАД"',
        "notice_number": "70001",
        "notice_type": "Повідомлення про відкриття провадження у справі про банкрутство",
        "case_number": "910/1234/26",
        "court_name": "Господарський суд міста Києва",
    }


def test_padding_and_line_breaks_are_collapsed(notices):
    assert notices[4]["firm_name"] == 'ПП "РЯДОК ДРУГИЙ"'


def test_missing_or_bad_date_is_none(notices):
    assert notices[4]["notice_date"] is None
    assert notices[5]["notice_date"] is None
    assert notices[5]["firm_name"] == 'ТОВ "КРИВА ДАТА"'


def test_empty_field_is_none(notices):
    assert notices[-1]["case_number"] is None


def test_parse_summary_is_logged(caplog):
    with caplog.at_level(logging.INFO, logger="riskua.ingest.bankruptcy"):
        list(parse_csv(sample_lines()))
    (event,) = [record for record in caplog.records if record.message == "bankruptcy_parsed"]
    fields = ("rows", "legal", "skipped", "malformed", "bad_dates")
    summary = {key: getattr(event, key) for key in fields}
    assert summary == {"rows": 12, "legal": 8, "skipped": 3, "malformed": 1, "bad_dates": 1}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("01.12.2026", date(2026, 12, 1)),
        ("31.02.2026", None),
        ("2026-12-01 00:00:00", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value) == expected


def test_clean():
    assert clean("  ТОВ   \n «А»  ") == "ТОВ «А»"
    assert clean("   ") is None


def test_header_in_other_order_with_extra_columns():
    lines = [
        '"court_name"\t"type"\t"firm_name"\t"case_number"\t"date"\t"number"\t"firm_edrpou"\t"x"\n',
        '"Суд"\t"Оголошення"\t"ТОВ ""А"""\t"1/2"\t"01.12.2026"\t"7"\t"12345678"\t"y"\n',
        "\n",
    ]
    (row,) = parse_csv(lines)
    assert row[1] == ("12345678", date(2026, 12, 1), 'ТОВ "А"', "7", "Оголошення", "1/2", "Суд")


def test_missing_column_stops_the_load():
    with pytest.raises(ValueError, match="bankruptcy_columns_missing: court_name"):
        list(parse_csv([HEADER.replace('\t"court_name"', "") + "\n"]))
    with pytest.raises(ValueError, match="firm_edrpou"):
        list(parse_csv([]))


def test_file_is_read_and_bad_byte_does_not_stop_the_load(tmp_path):
    assert len(list(parse_file(SAMPLE))) == 8
    path = tmp_path / "bankruptcy.csv"
    head = (HEADER + '\n"1"\t"01.12.2026"\t"Оголошення"\t"12345678"\t"ТОВ ').encode()
    path.write_bytes(head + b"\xff" + '"\t""\t"Суд"\n'.encode())
    (parsed,) = parse_file(path)
    assert parsed[1][2] == "ТОВ �"


def test_dataset_description():
    assert BANKRUPTCY.key == "bankruptcy"
    assert BANKRUPTCY.tables == (NOTICES,)
    assert BANKRUPTCY.parse is parse_file
