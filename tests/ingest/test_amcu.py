"""Тести riskua/ingest/amcu.py: розбір і об'єднання знімків АМКУ на вигаданих файлах.

Зразки — tests/fixtures/amcu/, їх пише make_samples.py: там біля кожного рядка описано, чи має
він потрапити в таблицю і з якого знімка.
"""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook

from riskua.ingest.amcu import (
    AMCU,
    RECORDS,
    Counts,
    Record,
    Snapshot,
    clean_code,
    column_positions,
    find_as_of,
    header_text,
    identity,
    is_person,
    is_record_row,
    merge,
    parse_date,
    parse_folder,
    read_as_of,
    read_snapshot,
    text,
    window_start,
)

SAMPLES = Path(__file__).parents[1] / "fixtures" / "amcu"
NEWER = SAMPLES / "zvedeni-vidomosti-04122026.xlsx"
OLDER = SAMPLES / "vidomosti-31.12.2025.xlsx"
NEWER_DAY = date(2026, 12, 4)
OLDER_DAY = date(2025, 12, 31)
HEAD = [
    ["", "", "Станом на", datetime(2026, 12, 4, tzinfo=UTC)],
    ["", "Зведені відомості"],
    [
        *("№ рішення у справі*", "Дата  рішення у справі", "Орган АМКУ, що прийняв рішення"),
        *("Суб’єкт господарювання, який вчинив порушення", "Ідентифікаційний номер"),
        *("№ судової справи", "Оскарження", "", "", "Перегляд", "", "", ""),
    ],
    [""] * 13,
    [
        *([""] * 6),
        *("Назва суду", "Дата рішення", "Зміст рішення#", "Рішення за результатами - №"),
        *("Рішення за результатами - дата", "Рішення за результатами - зміст", "Примітки"),
    ],
]


@pytest.fixture
def folder(tmp_path) -> Path:
    """Папка власника з обома знімками."""
    for path in (NEWER, OLDER):
        shutil.copy(path, tmp_path / path.name)
    return tmp_path


def records(folder: Path) -> list[Record]:
    rows = list(parse_folder(folder))
    assert {table for table, _ in rows} == {RECORDS.name}
    return [record for _, record in rows]


def by_code(found: list[Record], edrpou: str) -> list[Record]:
    return [record for record in found if record.edrpou == edrpou]


def record(edrpou: str, decided: date, as_of: date) -> Record:
    return Record(edrpou, "ТОВ", "1-р", decided, *([None] * 9), as_of)


def test_dataset_takes_xlsx_from_the_owner_folder():
    assert (AMCU.key, AMCU.tables, AMCU.package_id) == ("amcu", (RECORDS,), "")
    assert AMCU.inbox is not None
    assert AMCU.inbox.suffix == ".xlsx"
    assert RECORDS.columns[0] == "edrpou"


def test_as_of_is_read_from_the_file_not_its_name():
    assert read_as_of(NEWER) == NEWER_DAY
    assert read_as_of(OLDER) == OLDER_DAY


def test_newer_snapshot_alone():
    counts = Counts()
    snapshot = read_snapshot(NEWER, counts)
    assert snapshot.as_of == NEWER_DAY
    assert [record.edrpou for record in snapshot.records] == [
        "22222226",
        "33333334",
        "01880670",
        "05756783",
        "06949730",
        "00179000",
        "439038791",
        "88888888",
        "88888888",
        "88888888",
        "99999997",
        "13131313",
        "66666668",
    ]
    assert (counts.rows, counts.people, counts.no_code, counts.malformed) == (19, 3, 2, 1)


def test_snapshots_are_merged_newest_first(folder):
    found = records(folder)
    assert len(found) == 15
    sources = {(record.edrpou, record.as_of) for record in found}
    newer = {"22222226", "33333334", "01880670", "05756783", "06949730", "00179000"}
    newer |= {"439038791", "88888888", "99999997", "13131313", "66666668"}
    older = {"11111118", "55555557", "07654321"}
    assert sources == {(code, NEWER_DAY) for code in newer} | {(code, OLDER_DAY) for code in older}
    # Хибний код і прибране рішення зі старшого знімка не повертаються.
    assert not by_code(found, "33333331")
    assert not by_code(found, "44444442")


def test_people_never_reach_the_table(folder):
    found = records(folder)
    names = " ".join(record.subject_name or "" for record in found)
    assert "Тестов" not in names
    assert "Тестенко" not in names
    assert all(len(record.edrpou) <= 9 for record in found)
    # ФОП із восьмизначним номером — теж людина.
    assert not by_code(found, "77777771")


def test_two_courts_give_two_rows_and_a_copy_is_written_once(folder):
    courts = by_code(records(folder), "88888888")
    assert [record.court_case for record in courts] == ["910/1234/25", "910/5678/25"]
    first, second = courts
    assert (first.court_dates, first.court_result) == (
        "20.01.2026",
        "Про відмову у задоволенні позову",
    )
    assert second.court_dates == "09.09.2026 14.05.2026"
    # «-» у файлі — порожньо.
    assert (first.review_number, first.review_dates, first.review_result) == (None, None, None)


def test_fields_are_cleaned(folder):
    found = records(folder)
    (merged,) = by_code(found, "99999997")
    assert merged.subject_name == 'ТОВ "ЗЛИТІ РЯДКИ-ТЕСТ"'
    assert merged.authority == "Адмінколегія Північного міжобласного ТВ"
    (reviewed,) = by_code(found, "13131313")
    assert reviewed.decision_number == "52"
    assert (reviewed.review_number, reviewed.review_dates) == ("12-р", "03.03.2026")
    assert reviewed.review_result == "Рішення органу Комітету залишено без змін"
    assert reviewed.note == "реєстрацію припинено"
    (numbered,) = by_code(found, "01880670")
    assert numbered.decision_number == "№ 63/61-р/к"


@pytest.mark.parametrize(
    ("edrpou", "decided"),
    [
        ("01880670", date(2025, 3, 12)),
        ("05756783", date(2025, 5, 29)),
        ("06949730", date(2025, 10, 29)),
        ("07654321", date(2023, 7, 27)),
        ("55555557", date(2023, 12, 4)),
    ],
)
def test_decision_dates(folder, edrpou, decided):
    (found,) = by_code(records(folder), edrpou)
    assert found.decision_date == decided


def test_file_names_and_extras_do_not_matter(folder, tmp_path_factory):
    other = tmp_path_factory.mktemp("renamed")
    shutil.copy(NEWER, other / "a.XLSX")
    shutil.copy(OLDER, other / "z.xlsx")
    (other / "~$a.xlsx").write_bytes(b"lock")
    (other / "readme.txt").write_text("x", encoding="utf-8")
    renamed, original = records(other), records(folder)
    assert len(renamed) == len(original)
    assert set(renamed) == set(original)


def test_parse_summary_is_logged(folder, caplog):
    with caplog.at_level(logging.INFO, logger="riskua.ingest.amcu"):
        records(folder)
    (event,) = [entry for entry in caplog.records if entry.message == "amcu_parsed"]
    fields = ("files", "rows", "people", "no_code", "malformed", "superseded", "duplicates")
    summary = {name: getattr(event, name) for name in (*fields, "written")}
    assert summary == {
        "files": 2,
        "rows": 27,
        "people": 4,
        "no_code": 2,
        "malformed": 1,
        "superseded": 4,
        "duplicates": 1,
        "written": 15,
    }


def test_older_snapshot_gives_only_decisions_before_the_newer_window():
    older = Snapshot(
        OLDER_DAY,
        [
            record("1", date(2023, 12, 4), OLDER_DAY),
            record("2", date(2023, 12, 5), OLDER_DAY),
            record("3", date(2020, 1, 1), OLDER_DAY),
        ],
    )
    oldest = Snapshot(date(2024, 12, 31), [record("3", date(2020, 1, 1), date(2024, 12, 31))])
    newer = Snapshot(NEWER_DAY, [record("4", date(2024, 1, 1), NEWER_DAY)])
    counts = Counts()
    found = list(merge([oldest, older, newer], counts))
    assert [(item.edrpou, item.as_of) for item in found] == [
        ("4", NEWER_DAY),
        ("1", OLDER_DAY),
        ("3", OLDER_DAY),
    ]
    assert (counts.superseded, counts.duplicates) == (2, 0)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(2024, 1, 2, 10, 30, tzinfo=UTC), date(2024, 1, 2)),
        (date(2024, 1, 2), date(2024, 1, 2)),
        ("29.05.2020", date(2020, 5, 29)),
        (" 29 05  2020 ", date(2020, 5, 29)),
        ("29/10/2019", date(2019, 10, 29)),
        ("7/27/2023", date(2023, 7, 27)),
        ("3/4/2023", date(2023, 4, 3)),  # обидва числа до 12: порядок, як в Україні
        ("31.02.2023", None),
        ("20.022025", None),
        ("45123", None),
        (45123.0, None),
        ("", None),
        (None, None),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1880670, "1880670"),
        (41646241.0, "41646241"),
        (12.5, ""),
        ("О5756783", "05756783"),  # кирилична О
        ("O5756783", "05756783"),  # латинська O
        (" .06949739 ", "06949739"),
        ("00 179000", "00179000"),
        ("LV 40103947205", "LV40103947205"),
        (None, ""),
    ],
)
def test_clean_code(value, expected):
    assert clean_code(value) == expected


@pytest.mark.parametrize(
    ("name", "code", "expected"),
    [
        ("ФОП Тестовий Іван", "1234567890", True),
        ("фоп Тестовий", "", True),
        ("Фізична особа-підприємець Тестова Олена", "2345678901", True),
        ("ФОП Тестовий Василь", "77777771", True),
        ("Тестенко Петро Петрович", "3456789012", True),
        ('ТОВ "А"', "12345678", False),
        ('ТОВ "А"', "123456789", False),
        (None, "", False),
    ],
)
def test_is_person(name, code, expected):
    assert is_person(name, code) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  ТОВ \n «А» ", "ТОВ «А»"),
        ("-", None),
        ("", None),
        (None, None),
        (52.0, "52"),
        (52.5, "52.5"),
        (41646241, "41646241"),
        (date(2026, 1, 20), "20.01.2026"),
        (datetime(2026, 1, 20, 9, 0, tzinfo=UTC), "20.01.2026"),
    ],
)
def test_text(value, expected):
    assert text(value) == expected


def test_header_text_ignores_footnotes_spaces_and_apostrophes():
    assert header_text("№  рішення у справі*") == "№ рішення у справі"
    assert header_text("Суб’єкт господарювання") == "суб'єкт господарювання"
    assert header_text("Назва суду#") == "назва суду"
    assert header_text(None) == ""


def test_window_start():
    assert window_start(NEWER_DAY) == date(2023, 12, 4)
    assert window_start(date(2028, 2, 29)) == date(2025, 2, 28)


def test_record_rows():
    assert not is_record_row(["0", "А", "В", "1", "", "3", "4", "5", 6.0])
    assert not is_record_row(["", None, "  "])
    assert is_record_row(["", 4.0, 1.0, "54/1-р/к", date(2023, 3, 1)])


def test_identity_ignores_number_sign_spaces_and_case():
    first = record("1", date(2024, 1, 1), NEWER_DAY)._replace(decision_number="№ 63/61-р/к")
    second = first._replace(decision_number="63/61- Р/К", court_case="910/1/25")
    assert identity(first) == identity(second)


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ([["", "Станом на 04.12.2026"]], date(2026, 12, 4)),
        ([["Станом на", "", datetime(2026, 12, 4, tzinfo=UTC)]], date(2026, 12, 4)),
        ([["x"], ["СТАНОМ НА", "4.12.2026"]], date(2026, 12, 4)),
    ],
)
def test_find_as_of(head, expected):
    assert find_as_of(head, "x.xlsx") == expected


def test_missing_as_of_stops_the_load():
    with pytest.raises(ValueError, match=r"amcu_as_of_missing: x\.xlsx"):
        find_as_of([["Станом на", "невідомо"], ["Зведені відомості"]], "x.xlsx")


def test_columns_are_found_by_header():
    positions, start = column_positions(HEAD)
    assert positions["decision_number"] == 0
    assert positions["code"] == 4
    assert positions["court_name"] == 6
    assert positions["court_dates"] == 7
    assert positions["note"] == 12
    assert start == len(HEAD)


def test_missing_column_stops_the_load():
    head = [row[:12] for row in HEAD]
    with pytest.raises(ValueError, match="amcu_columns_missing: note"):
        column_positions(head)
    with pytest.raises(ValueError, match="amcu_header_missing"):
        column_positions(HEAD[:2])


def test_sheet_and_as_of_are_required(tmp_path):
    book = Workbook()
    book.worksheets[0].title = "Аркуш"
    book.save(tmp_path / "other.xlsx")
    with pytest.raises(ValueError, match=r"amcu_sheet_missing: other\.xlsx"):
        read_as_of(tmp_path / "other.xlsx")
    book.worksheets[0].title = "База"
    book.save(tmp_path / "plain.xlsx")
    with pytest.raises(ValueError, match=r"amcu_as_of_missing: plain\.xlsx"):
        read_snapshot(tmp_path / "plain.xlsx", Counts())
