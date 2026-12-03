"""Розвідка наборів (завдання 0.2): розбір завантаженого файла — архіву, CSV, XML чи тексту."""

from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from probe_report import cell, human_size, table_section, xml_section
from probe_stats import detect_encoding, scan_csv, scan_xml

# Невеликий текст (схема XSD, опис полів) показуємо як є.
PREVIEW_SUFFIXES = frozenset({".xsd", ".txt", ".md"})
PREVIEW_BYTES = 64 * 1024
PREVIEW_LINES = 300
# ZIP без позначки UTF-8 з Windows: імена файлів у cp866, а Python читає їх як cp437.
ZIP_UTF8_FLAG = 0x800


@dataclass(frozen=True, slots=True)
class Limits:
    """Скільки рядків CSV і записів XML читати; None — до кінця файла."""

    max_rows: int | None
    max_records: int | None


def progress(text: str) -> None:
    """Хід роботи в stderr: stdout — це звіт."""
    print(f"[розвідка] {text}", file=sys.stderr, flush=True)


def member_name(info: zipfile.ZipInfo) -> str:
    """Ім'я файла в ZIP; архіви з Windows пишуть кирилицю в cp866 без позначки UTF-8."""
    if info.flag_bits & ZIP_UTF8_FLAG:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp866")
    except UnicodeError:
        return info.filename


def text_preview(data: bytes) -> list[str]:
    """Невеликий текстовий файл (схема, опис) як є."""
    lines = data.decode(detect_encoding(data), errors="replace").splitlines()
    shown = [line.rstrip()[:200] for line in lines[:PREVIEW_LINES]]
    more = [f"… ще {len(lines) - PREVIEW_LINES} рядків"] if len(lines) > PREVIEW_LINES else []
    return ["```text", *shown, *more, "```"]


def describe_stream(name: str, stream: IO[bytes], size: int, limits: Limits) -> list[str]:
    """Розбір одного файла за розширенням."""
    suffix = Path(name).suffix.lower()
    if suffix == ".xml":
        progress(f"розбираю {name} ({human_size(size)})…")
        xml_stats, consumed = scan_xml(stream, limits.max_records)
        return xml_section(xml_stats, consumed, size)
    if suffix == ".csv" or (suffix == ".txt" and size > PREVIEW_BYTES):
        progress(f"розбираю {name} ({human_size(size)})…")
        table_stats, consumed = scan_csv(stream, limits.max_rows)
        return table_section(table_stats, consumed, size)
    if suffix in PREVIEW_SUFFIXES and size <= PREVIEW_BYTES:
        return text_preview(stream.read(PREVIEW_BYTES))
    return [f"Формат `{suffix or 'без розширення'}` не розбирається, розмір {human_size(size)}."]


def describe_file(path: Path, limits: Limits) -> list[str]:
    """Розбір завантаженого файла: архів — кожен файл усередині."""
    if not zipfile.is_zipfile(path):
        with path.open("rb") as stream:
            return describe_stream(path.name, stream, path.stat().st_size, limits)
    with zipfile.ZipFile(path) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        lines = [
            f"ZIP, файлів: {len(members)}.",
            "",
            "| Файл | Розмір | Стиснуто |",
            "| --- | ---: | ---: |",
            *(
                f"| `{cell(member_name(info))}` | {human_size(info.file_size)} "
                f"| {human_size(info.compress_size)} |"
                for info in members
            ),
        ]
        for info in members:
            with archive.open(info) as stream:
                section = describe_stream(member_name(info), stream, info.file_size, limits)
            lines += ["", f"#### {member_name(info)}", "", *section]
    return lines
