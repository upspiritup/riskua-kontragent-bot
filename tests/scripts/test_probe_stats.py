"""Тести scripts/probe_stats.py: маскування, кодування, розбір CSV і XML потоком."""

from __future__ import annotations

import io

import pytest

from probe_stats import (
    DISTINCT_LIMIT,
    SHAPES_SHOWN,
    CountingReader,
    FieldStats,
    detect_encoding,
    kind_of,
    looks_personal,
    mask,
    pick_data_delimiter,
    pick_delimiter,
    scan_csv,
    scan_xml,
)


def fill(*values: str) -> FieldStats:
    stats = FieldStats()
    for value in values:
        stats.add(value)
    return stats


# --- Маскування і вид значень


def test_mask_keeps_format_but_not_data():
    assert mask("ТОВ «Ромашка-1» від 12.03.2024") == "ААА «Ааааааа-9» ааа 99.99.9999"
    assert mask("Smith & Co") == "Aaaaa & Aa"


def test_mask_cuts_long_values():
    shape = mask("а" * 100)
    assert shape == "а" * 60 + "…"


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("40075815", "ціле"),
        ("-15", "ціле"),
        ("1250,50", "дробове"),
        ("0.5", "дробове"),
        ("12.03.2024", "дата"),
        ("12.03.2024 10:15:00", "дата"),
        ("2024-03-12", "дата ISO"),
        ("2024-03-12T10:15:00.123+02:00", "дата ISO"),
        ("припинено", "текст"),
    ],
)
def test_kind_of(value, kind):
    assert kind_of(value) == kind


@pytest.mark.parametrize(
    "value",
    [
        "Іваненко Петро Миколайович",
        "Ґудзь Олена",
        "ІВАНЕНКО ПЕТРО МИКОЛАЙОВИЧ",
        "Іваненко Петро Миколайович; Україна; 50%",
        "засновник: ІВАНЕНКО П.М.",
        "Іваненко П. М.",
        "John Smith",
        "1234567890",
        "(044) 123-45-67",
        "ivan@example.com",
    ],
)
def test_person_like_values_are_recognised(value):
    assert looks_personal(value)


@pytest.mark.parametrize(
    "value",
    [
        "Стягнення аліментів",
        "ЗАРЕЄСТРОВАНО",
        "в стані припинення",
        "Приватний виконавець",
        "Відділ ДВС",
        "123456",
    ],
)
def test_categories_are_not_person_like(value):
    assert not looks_personal(value)


# --- Статистика поля


def test_field_counts_filled_lengths_and_kinds():
    stats = fill("12", "", "  ", "123", "abc")
    assert (stats.seen, stats.filled) == (5, 3)
    assert (stats.min_length, stats.max_length) == (2, 3)
    assert stats.kinds == {"ціле": 2, "текст": 1}


def test_field_with_few_values_shows_frequent_categories():
    stats = fill(*["припинено"] * 5, *["зареєстровано"] * 6, "рідкісне")
    assert stats.categories == [("зареєстровано", 6), ("припинено", 5)]
    assert stats.rare_values == 1


def test_field_with_only_rare_values_shows_no_categories():
    assert fill("припинено", "зареєстровано").categories is None


def test_person_like_categories_are_hidden():
    assert fill(*["Іваненко Петро"] * 5, *["в стані припинення"] * 5).categories is None


def test_known_category_is_shown_even_if_it_looks_like_names():
    stats = FieldStats(known_category=True)
    for value in ["Стягнення на користь Пенсійного Фонду"] * 5 + ["(044) 123-45-67"] * 5:
        stats.add(value)
    assert stats.categories == [("Стягнення на користь Пенсійного Фонду", 5)]


def test_field_with_many_values_is_not_a_category():
    stats = fill(*(str(number) for number in range(DISTINCT_LIMIT + 5)))
    assert stats.many
    assert stats.categories is None
    assert len(stats.values) == DISTINCT_LIMIT


def test_field_keeps_a_few_distinct_shapes():
    stats = fill("1", "2", "12", "123", "1234")
    assert stats.shapes == ["9", "99", "999"]
    assert len(stats.shapes) == SHAPES_SHOWN


def test_replacement_characters_are_counted():
    assert fill("ok", "bad �").bad_chars == 1


# --- Кодування і роздільник


def test_detect_encoding():
    text = "Назва;Код\n"
    assert detect_encoding(b"\xef\xbb\xbf" + text.encode()) == "utf-8-sig"
    assert detect_encoding(text.encode("utf-8")) == "utf-8"
    assert detect_encoding(text.encode("cp1251")) == "cp1251"
    assert detect_encoding("﻿a".encode("utf-16-le")) == "utf-16"


def test_detect_encoding_tolerates_letter_cut_in_half():
    head = "Київ".encode()[:-1]
    assert detect_encoding(head) == "utf-8"


@pytest.mark.parametrize(
    ("line", "delimiter"),
    [("a;b;c", ";"), ("a,b", ","), ("a\tb\tc", "\t"), ("a|b", "|"), ("abc", ",")],
)
def test_pick_delimiter(line, delimiter):
    assert pick_delimiter(line) == delimiter


def test_data_delimiter_is_the_one_that_matches_header_columns():
    lines = ['"ТОВ ""А""","40075815","Стягнення податків, зборів"', '"Б","","аліменти"']
    assert pick_data_delimiter(lines, columns=3, fallback=";") == ","
    assert pick_data_delimiter(["a;b;c"], columns=3, fallback=";") == ";"


def test_data_delimiter_falls_back_to_header_one():
    assert pick_data_delimiter([], columns=3, fallback=";") == ";"
    assert pick_data_delimiter(["abc"], columns=3, fallback="|") == "|"


def test_counting_reader_returns_head_then_rest():
    reader = CountingReader(b"abc", io.BytesIO(b"defgh"))
    buffered = io.BufferedReader(reader, 4)
    assert buffered.read() == b"abcdefgh"
    assert reader.consumed == 8


# --- CSV


CSV_CP1251 = (
    "Назва;Код;Категорія;Опис\r\n"
    'ТОВ "А";40075815;стягнення боргу;"рядок\nз переносом"\r\n'
    'ПП "Б";12345678;стягнення боргу;\r\n'
    "ФОП;;аліменти;коротко;зайве\r\n"
).encode("cp1251")


def test_scan_csv_reads_cp1251_table():
    stats, consumed = scan_csv(io.BytesIO(CSV_CP1251), max_rows=None)
    assert (stats.encoding, stats.delimiter) == ("cp1251", ";")
    assert stats.columns == ["Назва", "Код", "Категорія", "Опис"]
    assert (stats.rows, stats.bad_rows, stats.complete) == (3, 1, True)
    code = stats.fields[1]
    assert (code.seen, code.filled) == (3, 2)
    assert stats.fields[2].values == {"стягнення боргу": 2, "аліменти": 1}
    assert consumed == len(CSV_CP1251)


DEBTORS = (
    "DEBTOR_NAME;DEBTOR_CODE;VD_CAT\r\n"
    '"ТОВ ""РОМАШКА №1""","40075815","Стягнення податків, зборів"\r\n'
    '"Іваненко Петро Миколайович","","Стягнення аліментів"\r\n'
    '"ПП ""ВОЛОШКА""","12345678","Стягнення податків, зборів"\r\n'
).encode("cp1251")


def test_scan_csv_reads_header_and_data_with_different_delimiters():
    stats, _ = scan_csv(io.BytesIO(DEBTORS), max_rows=None)
    assert (stats.header_delimiter, stats.delimiter) == (";", ",")
    assert stats.columns == ["DEBTOR_NAME", "DEBTOR_CODE", "VD_CAT"]
    assert (stats.rows, stats.bad_rows) == (3, 0)
    assert stats.fields[0].values['ТОВ "РОМАШКА №1"'] == 1
    assert stats.fields[2].values == {"Стягнення податків, зборів": 2, "Стягнення аліментів": 1}


def test_scan_csv_marks_known_category_columns():
    stats, _ = scan_csv(io.BytesIO(DEBTORS), max_rows=None, categories=frozenset({"VD_CAT"}))
    assert [field.known_category for field in stats.fields] == [False, False, True]


def test_scan_csv_preview_is_masked():
    stats, _ = scan_csv(io.BytesIO(DEBTORS), max_rows=None)
    assert stats.preview[1] == '"Аааааааа Ааааа Ааааааааааа","","Ааааааааа ааааааааа"'
    assert len(stats.preview) == 3


def test_scan_csv_masks_header_that_looks_like_data():
    data = "Іваненко Петро;40075815\nПетренко Іван;12345678\n".encode()
    stats, _ = scan_csv(io.BytesIO(data), max_rows=None)
    assert stats.columns == ["Аааааааа Ааааа", "99999999"]


def test_scan_csv_stops_at_max_rows():
    stats, _ = scan_csv(io.BytesIO(CSV_CP1251), max_rows=2)
    assert (stats.rows, stats.complete) == (2, False)


def test_scan_csv_of_empty_file():
    stats, consumed = scan_csv(io.BytesIO(b""), max_rows=None)
    assert (stats.columns, stats.rows, consumed) == ([], 0, 0)


# --- XML


XML_CP1251 = """<?xml version="1.0" encoding="windows-1251"?>
<DATA>
  <SUBJECT id="1">
    <NAME>ТОВ "РОМАШКА"</NAME>
    <EDRPOU>40075815</EDRPOU>
    <STAN>зареєстровано</STAN>
    <FOUNDERS><FOUNDER>Іваненко Петро Миколайович</FOUNDER></FOUNDERS>
  </SUBJECT>
  <SUBJECT id="2">
    <NAME>ПП "ВОЛОШКА"</NAME>
    <EDRPOU>12345678</EDRPOU>
    <STAN>припинено</STAN>
    <FOUNDERS/>
  </SUBJECT>
</DATA>
""".encode("cp1251")


def test_scan_xml_collects_fields_by_path():
    stats, consumed = scan_xml(io.BytesIO(XML_CP1251), max_records=None)
    assert stats.declared_encoding == "windows-1251"
    assert (stats.root, stats.record_tag, stats.records) == ("DATA", "SUBJECT", 2)
    assert stats.complete
    assert stats.fields["SUBJECT/STAN"].values == {"зареєстровано": 1, "припинено": 1}
    assert stats.fields["SUBJECT/@id"].filled == 2
    assert stats.fields["SUBJECT/FOUNDERS/FOUNDER"].filled == 1
    assert stats.elements["SUBJECT/FOUNDERS"] == 2
    assert consumed == len(XML_CP1251)


def test_scan_xml_marks_known_category_paths():
    stats, _ = scan_xml(io.BytesIO(XML_CP1251), None, frozenset({"SUBJECT/STAN"}))
    assert stats.fields["SUBJECT/STAN"].known_category
    assert not stats.fields["SUBJECT/NAME"].known_category


def test_scan_xml_stops_at_max_records():
    stats, _ = scan_xml(io.BytesIO(XML_CP1251), max_records=1)
    assert (stats.records, stats.complete) == (1, False)


def test_scan_xml_reports_broken_file():
    stats, _ = scan_xml(io.BytesIO(b"<DATA><SUBJECT></DATA>"), max_records=None)
    assert not stats.complete
    assert stats.error is not None
    assert "mismatched tag" in stats.error
