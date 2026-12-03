"""Тести scripts/probe_files.py: імена в ZIP, текстові файли, непідтримані формати."""

from __future__ import annotations

import io
import zipfile

from probe_files import Limits, describe_file, describe_stream, member_name, text_preview

LIMITS = Limits(max_rows=None, max_records=None)


def test_member_name_fixes_cp866_names_from_windows_archives():
    info = zipfile.ZipInfo("Опис структури.txt".encode("cp866").decode("cp437"))
    assert member_name(info) == "Опис структури.txt"


def test_member_name_keeps_utf8_names():
    info = zipfile.ZipInfo("Опис.txt")
    info.flag_bits |= 0x800
    assert member_name(info) == "Опис.txt"


def test_text_preview_shows_small_text_as_is():
    lines = text_preview('<xs:schema>\n  <xs:element name="NAME"/>\n'.encode("cp1251"))
    assert lines == ["```text", "<xs:schema>", '  <xs:element name="NAME"/>', "```"]


def test_text_preview_cuts_long_files():
    lines = text_preview(("рядок\n" * 400).encode())
    assert lines[-2] == "… ще 100 рядків"


def test_unknown_format_is_only_listed():
    lines = describe_stream("report.xlsx", io.BytesIO(b"PK"), 2048, LIMITS)
    assert lines == ["Формат `.xlsx` не розбирається, розмір 2,0 КБ."]


def test_small_csv_is_scanned_not_shown():
    data = "ПІБ;Код\nІваненко Петро;1234567890\n".encode()
    lines = describe_stream("small.csv", io.BytesIO(data), len(data), LIMITS)
    assert "Іваненко" not in "\n".join(lines)


def test_describe_file_walks_zip_members(tmp_path):
    path = tmp_path / "data.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("schema.xsd", "<xs:schema/>")
        archive.writestr("data.xml", "<DATA><R><A>1</A></R></DATA>")
    report = "\n".join(describe_file(path, LIMITS))
    assert "ZIP, файлів: 2." in report
    assert "#### schema.xsd" in report
    assert "<xs:schema/>" in report
    assert "#### data.xml" in report
    assert "корінь `DATA`, запис `R`" in report


def test_describe_file_reads_plain_csv(tmp_path):
    path = tmp_path / "data.csv"
    path.write_bytes(b"a,b\n1,2\n")
    assert "Рядків: 1 (прочитано весь файл)." in describe_file(path, LIMITS)
