"""Розвідка наборів (завдання 0.2): розбір завантаженого файла — архіву, CSV, XML чи тексту."""

from __future__ import annotations

import shutil
import sys
import tempfile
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
# Ім'я файла в ZIP без цієї позначки Python читає як cp437.
ZIP_UTF8_FLAG = 0x800
# Архів в архіві розбираємо на один рівень углиб і лише такого розміру: так Держстат пакує
# форми звітності, а глибше чи більше — уже схоже на «zip-бомбу».
MAX_DEPTH = 1
NESTED_LIMIT_BYTES = 2 * 1024**3
COPY_CHUNK_BYTES = 1024 * 1024
# Скільки файлів архіву показати в переліку і скільки розібрати. У Держстату кожен звіт
# кожної компанії — окремий XML, тисячі однакових файлів: досить кількох, решта — числом.
MEMBERS_LISTED = 20
MEMBERS_DESCRIBED = 10
NESTED_MEMBERS_DESCRIBED = 2


@dataclass(frozen=True, slots=True)
class Limits:
    """Скільки рядків CSV і записів XML читати (None — до кінця файла) і які поля — довідники."""

    max_rows: int | None
    max_records: int | None
    categories: frozenset[str] = frozenset()


def progress(text: str) -> None:
    """Хід роботи в stderr: stdout — це звіт."""
    print(f"[розвідка] {text}", file=sys.stderr, flush=True)


def member_name(info: zipfile.ZipInfo) -> str:
    """Ім'я файла в ZIP без позначки UTF-8: насправді там UTF-8 або, з Windows, cp866."""
    if info.flag_bits & ZIP_UTF8_FLAG:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeError:
        return info.filename
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp866", errors="replace")


def text_preview(data: bytes) -> list[str]:
    """Невеликий текстовий файл (схема, опис) як є."""
    lines = data.decode(detect_encoding(data), errors="replace").splitlines()
    shown = [line.rstrip()[:200] for line in lines[:PREVIEW_LINES]]
    more = [f"… ще {len(lines) - PREVIEW_LINES} рядків"] if len(lines) > PREVIEW_LINES else []
    return ["```text", *shown, *more, "```"]


def describe_stream(
    name: str, stream: IO[bytes], size: int, limits: Limits, depth: int = 0
) -> list[str]:
    """Розбір одного файла за розширенням; depth — рівень вкладеності архівів."""
    suffix = Path(name).suffix.lower()
    if suffix == ".zip" and depth < MAX_DEPTH and size <= NESTED_LIMIT_BYTES:
        return _describe_nested(stream, limits, depth + 1)
    if suffix == ".xml":
        progress(f"розбираю {name} ({human_size(size)})…")
        xml_stats, consumed = scan_xml(stream, limits.max_records, limits.categories)
        return xml_section(xml_stats, consumed, size)
    if suffix == ".csv" or (suffix == ".txt" and size > PREVIEW_BYTES):
        progress(f"розбираю {name} ({human_size(size)})…")
        table_stats, consumed = scan_csv(stream, limits.max_rows, limits.categories)
        return table_section(table_stats, consumed, size)
    if suffix in PREVIEW_SUFFIXES and size <= PREVIEW_BYTES:
        return text_preview(stream.read(PREVIEW_BYTES))
    return [f"Формат `{suffix or 'без розширення'}` не розбирається, розмір {human_size(size)}."]


def _describe_nested(stream: IO[bytes], limits: Limits, depth: int) -> list[str]:
    """Архів усередині архіву: копія в тимчасовий файл і той самий розбір рівнем глибше."""
    with tempfile.TemporaryDirectory(prefix="riskua-probe-") as folder:
        path = Path(folder) / "nested.zip"
        with path.open("wb") as file:
            shutil.copyfileobj(stream, file, COPY_CHUNK_BYTES)
        return describe_file(path, limits, depth)


def describe_file(path: Path, limits: Limits, depth: int = 0) -> list[str]:
    """Розбір завантаженого файла: архів — кожен файл усередині, але не більше кількох."""
    if not zipfile.is_zipfile(path):
        with path.open("rb") as stream:
            return describe_stream(path.name, stream, path.stat().st_size, limits, depth)
    with zipfile.ZipFile(path) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        lines = _members_table(members)
        limit = MEMBERS_DESCRIBED if depth == 0 else NESTED_MEMBERS_DESCRIBED
        for info in members[:limit]:
            name = member_name(info)
            with archive.open(info) as stream:
                section = describe_stream(name, stream, info.file_size, limits, depth)
            lines += ["", f"{'#' * (4 + depth)} {name}", "", *section]
    if len(members) > limit:
        lines += ["", f"Інші {len(members) - limit} файлів архіву не розбиралися."]
    return lines


def _members_table(members: list[zipfile.ZipInfo]) -> list[str]:
    """Перелік файлів архіву: перші MEMBERS_LISTED, далі — скільки ще і скільки важать."""
    shown = members[:MEMBERS_LISTED]
    lines = [
        f"ZIP, файлів: {len(members)}.",
        "",
        "| Файл | Розмір | Стиснуто |",
        "| --- | ---: | ---: |",
        *(
            f"| `{cell(member_name(info))}` | {human_size(info.file_size)} "
            f"| {human_size(info.compress_size)} |"
            for info in shown
        ),
    ]
    rest = members[MEMBERS_LISTED:]
    if rest:
        size = human_size(sum(info.file_size for info in rest))
        lines.append(f"| … ще {len(rest)} файлів | {size} | |")
    return lines
