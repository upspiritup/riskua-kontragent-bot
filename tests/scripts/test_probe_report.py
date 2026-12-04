"""Тести scripts/probe_report.py: числа, розміри і таблиці звіту розвідки."""

from __future__ import annotations

import io

import pytest

from probe_report import (
    cell,
    coverage,
    examples,
    human_size,
    kind_text,
    number,
    percent,
    table_section,
    xml_section,
)
from probe_stats import FieldStats, scan_csv, scan_xml


@pytest.mark.parametrize(
    ("size", "text"),
    [(None, "—"), (0, "0 Б"), (1023, "1023 Б"), (1536, "1,5 КБ"), (3 * 1024**3, "3,0 ГБ")],
)
def test_human_size(size, text):
    assert human_size(size) == text


def test_number_and_percent():
    assert number(1_650_000) == "1 650 000"
    assert percent(1, 3) == "33 %"
    assert percent(1, 1000) == "<1 %"
    assert percent(0, 5) == "0 %"
    assert percent(1, 0) == "—"


def test_cell_escapes_table_syntax():
    assert cell("a|b\nc") == "a\\|b c"


def test_kind_text_for_mixed_values():
    stats = FieldStats()
    for value in ["1", "2", "3", "x"]:
        stats.add(value)
    assert kind_text(stats) == "ціле 75 %, текст 25 %"
    assert kind_text(FieldStats()) == "—"


def test_examples_show_frequent_categories_but_only_shapes_of_other_values():
    category = FieldStats()
    for value in ["припинено"] * 5 + ["зареєстровано"] * 7 + ["скасовано"]:
        category.add(value)
    assert examples(category) == "«зареєстровано» 7; «припинено» 5; рідкісних: 1"
    names = FieldStats()
    for _ in range(5):
        names.add("Іваненко Петро")
    assert examples(names) == "`Аааааааа Ааааа`"


def test_examples_cut_long_category_values():
    category = FieldStats()
    for _ in range(5):
        category.add("я" * 100)
    assert examples(category) == f"«{'я' * 80}…» 5"


def test_coverage_estimates_full_count():
    assert coverage(10, True, 100, 100) == "10 (прочитано весь файл)"
    assert coverage(10, False, 25, 100) == "10 з ≈ 40 (прочитано 25 % файла)"
    assert coverage(10, False, 0, None) == "10 (прочитано не весь файл)"


def test_table_section_has_summary_and_masked_rows():
    data = "Боржник;Код\nІваненко Петро;1234567890\n".encode()
    stats, consumed = scan_csv(io.BytesIO(data), max_rows=None)
    report = "\n".join(table_section(stats, consumed, len(data)))
    assert "CSV, кодування utf-8, роздільник «;», колонок: 2." in report
    assert "Рядків: 1 (прочитано весь файл)." in report
    assert "Іваненко" not in report
    assert "1234567890" not in report
    assert "`9999999999`" in report


def test_table_section_names_both_delimiters_and_shows_masked_rows():
    data = 'A;B\n"Іваненко","1"\n'.encode()
    stats, consumed = scan_csv(io.BytesIO(data), max_rows=None)
    report = "\n".join(table_section(stats, consumed, len(data)))
    assert "роздільник «,» (у заголовку — «;»), колонок: 2." in report
    assert "Перші рядки даних, замасковано:" in report
    assert '"Аааааааа","9"' in report


def test_xml_section_names_record_and_parent_elements():
    data = b"<DATA><R><NAME>A</NAME><LIST><ITEM>1</ITEM></LIST></R></DATA>"
    stats, consumed = scan_xml(io.BytesIO(data), max_records=None)
    report = "\n".join(xml_section(stats, consumed, len(data)))
    assert "корінь `DATA`, запис `R`" in report
    assert "Записів: 1 (прочитано весь файл)." in report
    assert "Елементи з вкладеними: `R` 1; `R/LIST` 1." in report
    assert "| `R/LIST/ITEM` |" in report
