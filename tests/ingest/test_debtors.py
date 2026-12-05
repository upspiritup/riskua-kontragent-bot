"""Тести riskua/ingest/debtors.py: розбір CSV реєстру боржників на синтетичному зразку."""

from __future__ import annotations

import io
import logging
import zipfile
from pathlib import Path

import pytest

from riskua.ingest.debtors import (
    DEBTORS,
    RECORDS,
    is_tax_publisher,
    legal_code,
    parse_archive,
    parse_csv,
)

SAMPLE = Path(__file__).parents[1] / "fixtures" / "debtors" / "erb_sample.csv"
HEADER = '"DEBTOR_NAME";"DEBTOR_CODE";"PUBLISHER";"ORG_NAME";"VP_ORDERNUM";"VD_CAT"'


def sample_lines() -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(SAMPLE.read_bytes()), encoding="cp1251", newline="")


def as_dicts(rows: list) -> list[dict]:
    assert {table for table, _ in rows} <= {RECORDS.name}
    return [dict(zip(RECORDS.columns, values, strict=True)) for _, values in rows]


@pytest.fixture(scope="module")
def records() -> list[dict]:
    return as_dicts(list(parse_csv(sample_lines())))


def zipped(tmp_path: Path, members: dict[str, bytes]) -> Path:
    path = tmp_path / "debtors-29-ex_csv_erb"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return path


def test_only_legal_entities_are_kept(records):
    codes = [record["edrpou"] for record in records]
    assert codes == ["01234567", "00004567", "01234567", "123456789", "33333333", "33333333"]


def test_people_never_reach_the_table(records):
    # Ні людини без коду, ні ФОП із податковим номером, ні дати народження.
    assert not any("ІВАН" in (record["debtor_name"] or "") for record in records)
    assert all("1980" not in str(value) for record in records for value in record.values())


def test_fields_of_a_record(records):
    first = records[0]
    assert first["debtor_name"] == 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ТЕСТОВИЙ ПРИКЛАД"'
    assert first["proceeding_number"] == "61234567"
    assert first["category"] == "стягнення коштів на користь держави"
    assert first["enforcement_office"].startswith("Печерський відділ державної виконавчої")
    assert first["publisher"] == "Головне управління ДПС у Київській області"


def test_quotes_and_commas_inside_fields(records):
    assert records[1]["debtor_name"] == 'ПРИВАТНЕ ПІДПРИЄМСТВО "КОМА, КРАПКА"'
    assert records[1]["enforcement_office"].startswith("Приватний виконавець")


def test_empty_field_is_none(records):
    assert records[-1]["category"] is None


def test_parse_summary_is_logged(caplog):
    with caplog.at_level(logging.INFO, logger="riskua.ingest.debtors"):
        list(parse_csv(sample_lines()))
    (event,) = [record for record in caplog.records if record.message == "debtors_parsed"]
    summary = {key: getattr(event, key) for key in ("rows", "legal", "skipped", "malformed", "tax")}
    assert summary == {"rows": 9, "legal": 6, "skipped": 2, "malformed": 1, "tax": 3}
    assert event.tax_share_percent == 50.0


@pytest.mark.parametrize(
    ("publisher", "expected"),
    [
        ("Головне управління ДПС у Київській області", True),
        ("Офіс великих платників податків", True),
        ("Державна податкова інспекція у Печерському районі", True),
        ("Головне управління ДФС у м. Києві", True),
        ("Державна фіскальна служба України", True),
        ("Верхньодніпровська ОДПІ", True),
        ("коломийська ОДПІ", True),
        ("СДПІ по роботі з великими платниками у м. Києві", True),
        ("МДПІ у м. Ірпені", True),
        ("ДПI у Печерському районі", True),  # І латинською
        ("ДПА у Київській області", True),
        ("Головне управління Міндоходів у Київській області", True),
        ("Окружний адміністративний суд міста Києва", False),
        ("Київська міська рада", False),
        ("Адміністрація ДПСУ", False),
        ("ГУ ПФУ в м. Києві", False),
        ("Укртрансбезпека", False),
        ("", False),
        (None, False),
    ],
)
def test_is_tax_publisher(publisher, expected):
    assert is_tax_publisher(publisher) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12345678", "12345678"),
        (" 4567 ", "00004567"),
        ("123456789", "123456789"),
        ("1234567890", None),
        ("", None),
        ("1234567А", None),
    ],
)
def test_legal_code(value, expected):
    assert legal_code(value) == expected


def test_header_with_data_delimiter_and_extra_columns():
    lines = [
        HEADER.replace(";", ",") + ',"EXTRA"\r\n',
        '"ТОВ ""А""","12345678","ГУ ДПС","Відділ ДВС","100","стягнення коштів","x"\r\n',
        "\r\n",
    ]
    (row,) = parse_csv(lines)
    assert row[1] == ("12345678", 'ТОВ "А"', "100", "стягнення коштів", "Відділ ДВС", "ГУ ДПС")


def test_missing_column_stops_the_load():
    with pytest.raises(ValueError, match="debtors_columns_missing: VD_CAT"):
        list(parse_csv([HEADER.replace(';"VD_CAT"', "") + "\r\n"]))
    with pytest.raises(ValueError, match="DEBTOR_CODE"):
        list(parse_csv([]))


def test_archive_is_read_without_unpacking(tmp_path):
    path = zipped(tmp_path, {"29-ex_csv_erb.csv": SAMPLE.read_bytes(), "readme.txt": b"x"})
    assert len(list(parse_archive(path))) == 6


def test_unknown_cp1251_byte_does_not_stop_the_load(tmp_path):
    data = (HEADER + "\r\n").encode("cp1251") + b'"\x98","12345678","","","1",""\r\n'
    path = zipped(tmp_path, {"erb.csv": data})
    (row,) = parse_archive(path)
    assert row[1][1] == "�"


def test_archive_must_hold_one_csv(tmp_path):
    with pytest.raises(ValueError, match="found 2"):
        list(parse_archive(zipped(tmp_path, {"a.csv": b"", "b.csv": b""})))


def test_dataset_description():
    assert DEBTORS.key == "debtors"
    assert DEBTORS.tables == (RECORDS,)
    assert DEBTORS.parse is parse_archive
