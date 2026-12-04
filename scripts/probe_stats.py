"""Розвідка наборів (завдання 0.2): статистика полів CSV і XML потоком, без файла в пам'яті.

Значення у звіті маскуються: літери — «А»/«а» (латинські — «A»/«a»), цифри — «9». Видно
формат (дати, коди, довжини), але не самі дані: репозиторій публічний, а в наборах є імена
людей. Справжні значення показуються лише для полів-довідників (статус, категорія), якщо
вони не схожі на ПІБ чи податковий номер.
"""

from __future__ import annotations

import codecs
import csv
import io
import re
from collections import Counter
from collections.abc import Buffer, Iterator
from dataclasses import dataclass, field
from typing import IO
from xml.parsers import expat

# Скільки різних значень поля рахувати; далі — «багато».
DISTINCT_LIMIT = 1000
# Поле з такою кількістю різних значень — довідник: показуємо самі значення,
# але лише ті, що трапляються щонайменше CATEGORY_MIN_COUNT разів: у поодиноких
# значеннях найчастіше й ховаються дані конкретних людей. Категорій стягнення в реєстрі
# боржників — 56, тож межа з запасом.
CATEGORY_LIMIT = 100
CATEGORY_MIN_COUNT = 5
# Вид і форму значення визначаємо за першими стількома: далі вони рідко змінюються.
SAMPLE_VALUES = 10_000
SHAPES_SHOWN = 3
SHAPE_LENGTH = 60
CHUNK_BYTES = 1024 * 1024
DELIMITERS = ";,\t|"
# Скільки перших рядків даних брати, щоб вибрати роздільник; скільки з них показати у звіті.
SNIFF_LINES = 200
PREVIEW_ROWS = 3
PREVIEW_LENGTH = 300
# Найдовше поле CSV: у реєстрах трапляються довгі описи, а стандартна межа — 128 КБ.
CSV_FIELD_LIMIT = 16 * 1024 * 1024

# ПІБ: два-три слова з великої літери або великими літерами, кирилицею чи латиницею,
# або прізвище з ініціалами. Шукаємо будь-де у значенні: «Іваненко Петро; Україна; 50 %».
TITLE = r"[А-ЯІЇЄҐ][а-яіїєґ'’ʼ-]+|[A-Z][a-z'’ʼ-]+"
UPPER = r"[А-ЯІЇЄҐ'’ʼ-]{2,}|[A-Z'’ʼ-]{2,}"
INITIAL = r"[А-ЯІЇЄҐA-Z]\."
PERSON_NAME = re.compile(
    rf"(?:{TITLE})(?:\s+(?:{TITLE})){{1,2}}"
    rf"|(?:{UPPER})(?:\s+(?:{UPPER})){{1,2}}"
    rf"|(?:{TITLE}|{UPPER})\s+{INITIAL}\s?(?:{INITIAL})?"
)
# Телефон, РНОКПП, рахунок, номер документа: сім і більше цифр у значенні.
PERSONAL_DIGITS = 7
KINDS = (
    ("ціле", re.compile(r"-?\d+")),
    ("дробове", re.compile(r"-?\d+[.,]\d+")),
    ("дата", re.compile(r"\d{2}\.\d{2}\.\d{4}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?")),
    ("дата ISO", re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?\S*")),
)


def mask(value: str, limit: int = SHAPE_LENGTH) -> str:
    """Форма значення без самих даних: літери -> А/а (кирилиця) чи A/a (латиниця), цифри -> 9."""
    shape = "".join(_shape(char) for char in value[:limit])
    return shape + ("…" if len(value) > limit else "")


def _shape(char: str) -> str:
    if char.isdigit():
        return "9"
    if not char.isalpha():
        return char
    if "\u0400" <= char <= "\u04ff":
        return "А" if char.isupper() else "а"
    return "A" if char.isupper() else "a"


def kind_of(value: str) -> str:
    """Вид значення: ціле, дробове, дата або текст."""
    for name, pattern in KINDS:
        if pattern.fullmatch(value):
            return name
    return "текст"


def looks_like_contact(value: str) -> bool:
    """Телефон, податковий номер, рахунок чи пошта: сім і більше цифр або «@»."""
    return sum(char.isdigit() for char in value) >= PERSONAL_DIGITS or "@" in value


def looks_personal(value: str) -> bool:
    """Схоже на ПІБ, телефон, податковий номер чи пошту: такі значення у звіт не потрапляють."""
    return bool(PERSON_NAME.search(value)) or looks_like_contact(value)


@dataclass
class FieldStats:
    """Статистика одного поля: колонки CSV, тексту чи атрибута елемента XML.

    known_category — поле назване довідником у переліку наборів. Перевірки на ПІБ для нього
    немає: назви категорій на кшталт «… Закону України» схожі на імена. Телефони, пошта й
    номери ховаються все одно.
    """

    known_category: bool = False
    seen: int = 0
    filled: int = 0
    min_length: int = 0
    max_length: int = 0
    bad_chars: int = 0
    many: bool = False
    kinds: Counter[str] = field(default_factory=Counter)
    values: Counter[str] = field(default_factory=Counter)
    shapes: list[str] = field(default_factory=list)

    def add(self, raw: str) -> None:
        """Ще одне значення поля."""
        self.seen += 1
        value = raw.strip()
        if not value:
            return
        self.filled += 1
        length = len(value)
        self.max_length = max(self.max_length, length)
        self.min_length = min(self.min_length or length, length)
        if self.filled <= SAMPLE_VALUES:
            self._sample(value)
        if value in self.values or len(self.values) < DISTINCT_LIMIT:
            self.values[value] += 1
        else:
            self.many = True

    def _sample(self, value: str) -> None:
        self.kinds[kind_of(value)] += 1
        self.bad_chars += "�" in value
        shape = mask(value)
        if len(self.shapes) < SHAPES_SHOWN and shape not in self.shapes:
            self.shapes.append(shape)

    @property
    def categories(self) -> list[tuple[str, int]] | None:
        """Часті значення поля-довідника з кількістю; None — поле не довідник або схоже на людей."""
        if self.many or not self.values or len(self.values) > CATEGORY_LIMIT:
            return None
        if not self.known_category and any(looks_personal(value) for value in self.values):
            return None
        common = self.values.most_common()
        return [
            (value, count)
            for value, count in common
            if count >= CATEGORY_MIN_COUNT and not looks_like_contact(value)
        ] or None

    @property
    def rare_values(self) -> int:
        """Скільки різних значень трапилися рідше за CATEGORY_MIN_COUNT разів."""
        return sum(count < CATEGORY_MIN_COUNT for count in self.values.values())


@dataclass
class TableStats:
    """Результат розбору CSV. Роздільник заголовка буває іншим, ніж у даних."""

    encoding: str
    header_delimiter: str
    delimiter: str
    columns: list[str]
    fields: list[FieldStats]
    preview: list[str] = field(default_factory=list)
    rows: int = 0
    bad_rows: int = 0
    complete: bool = True
    error: str | None = None


@dataclass
class XmlStats:
    """Результат розбору XML: поля за шляхом від кореня і кількість записів."""

    declared_encoding: str | None = None
    root: str = ""
    records: int = 0
    complete: bool = True
    error: str | None = None
    elements: Counter[str] = field(default_factory=Counter)
    fields: dict[str, FieldStats] = field(default_factory=dict)

    @property
    def record_tag(self) -> str:
        """Елемент-запис: найчастіший прямий нащадок кореня."""
        top = [(count, path) for path, count in self.elements.items() if "/" not in path]
        return max(top)[1] if top else ""


class CountingReader(io.RawIOBase):
    """Потік із уже прочитаним початком попереду; рахує прочитані байти для оцінок."""

    def __init__(self, head: bytes, rest: IO[bytes]) -> None:
        self._head = head
        self._rest = rest
        self.consumed = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Buffer) -> int:
        view = memoryview(buffer).cast("B")
        data = self._head[: len(view)] if self._head else self._rest.read(len(view))
        self._head = self._head[len(data) :]
        view[: len(data)] = data
        self.consumed += len(data)
        return len(data)


def detect_encoding(head: bytes) -> str:
    """Кодування за початком файла: BOM, інакше UTF-8, якщо він читається, інакше cp1251."""
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    try:
        # final=False: шматок може обриватися посеред багатобайтової літери.
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return "cp1251"
    return "utf-8"


def pick_delimiter(first_line: str) -> str:
    """Роздільник, якого найбільше в першому рядку; без жодного — кома."""
    best = max(DELIMITERS, key=first_line.count)
    return best if first_line.count(best) else ","


def pick_data_delimiter(lines: list[str], columns: int, fallback: str) -> str:
    """Роздільник даних: за ним рядки найчастіше мають стільки полів, скільки в заголовку.

    Буває, що заголовок розділено «;», а дані — «,» в лапках (реєстр боржників).
    За рівного рахунку перевага роздільнику заголовка.
    """

    def matches(delimiter: str) -> int:
        return sum(len(row) == columns for row in csv.reader(lines, delimiter=delimiter))

    best = max(DELIMITERS, key=lambda delimiter: (matches(delimiter), delimiter == fallback))
    return best if matches(best) else fallback


def column_name(cell: str) -> str:
    """Назва колонки; якщо файл без заголовка і там дані про людину — лише її форма."""
    return mask(cell) if looks_personal(cell) else cell


def scan_csv(
    stream: IO[bytes], max_rows: int | None, categories: frozenset[str] = frozenset()
) -> tuple[TableStats, int]:
    """Розбирає CSV потоком. Повертає статистику і скільки байтів прочитано.

    categories — назви колонок-довідників, чиї значення показуємо без перевірки на ПІБ.
    """
    head = stream.read(CHUNK_BYTES)
    encoding = detect_encoding(head)
    lines = head.decode(encoding, errors="replace").splitlines()
    # Останній рядок шматка може бути обрізаним, якщо файл довший за шматок.
    sample = lines[1 : -1 if len(head) == CHUNK_BYTES else None][:SNIFF_LINES]
    reader_stream = CountingReader(head, stream)
    text = io.TextIOWrapper(
        io.BufferedReader(reader_stream, CHUNK_BYTES), encoding, errors="replace", newline=""
    )
    csv.field_size_limit(CSV_FIELD_LIMIT)
    header_delimiter = pick_delimiter(lines[0] if lines else "")
    header = next(csv.reader([text.readline()], delimiter=header_delimiter), [])
    delimiter = pick_data_delimiter(sample, len(header), header_delimiter)
    stats = TableStats(
        encoding,
        header_delimiter,
        delimiter,
        [column_name(cell) for cell in header],
        [FieldStats(known_category=cell in categories) for cell in header],
        preview=[mask(line, PREVIEW_LENGTH) for line in sample[:PREVIEW_ROWS]],
    )
    try:
        _scan_rows(csv.reader(text, delimiter=delimiter), stats, max_rows)
    except csv.Error as error:
        stats.complete, stats.error = False, f"рядок {stats.rows + 2}: {error}"
    return stats, reader_stream.consumed


def _scan_rows(rows: Iterator[list[str]], stats: TableStats, max_rows: int | None) -> None:
    for row in rows:
        if max_rows is not None and stats.rows >= max_rows:
            stats.complete = False
            return
        stats.rows += 1
        if len(row) != len(stats.columns):
            stats.bad_rows += 1
        for value, field_stats in zip(row, stats.fields, strict=False):
            field_stats.add(value)


class _EnoughRecordsError(Exception):
    """Прочитано стільки записів, скільки просили: далі файл не розбираємо."""


class _XmlWalker:
    """Обробники expat: шлях до поточного елемента, текст листків, атрибути."""

    def __init__(
        self, stats: XmlStats, max_records: int | None, categories: frozenset[str]
    ) -> None:
        self.stats = stats
        self.max_records = max_records
        self.categories = categories
        self.path: list[str] = []
        self.texts: list[list[str]] = []
        self.parents: list[bool] = []

    def declaration(self, version: str, encoding: str | None, standalone: int) -> None:
        self.stats.declared_encoding = encoding

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if self.parents:
            self.parents[-1] = True
        self.path.append(tag)
        self.texts.append([])
        self.parents.append(False)
        if len(self.path) == 1:
            self.stats.root = tag
            return
        key = "/".join(self.path[1:])
        self.stats.elements[key] += 1
        for name, value in attributes.items():
            self._field(f"{key}/@{name}").add(value)

    def text(self, data: str) -> None:
        if self.texts:
            self.texts[-1].append(data)

    def end(self, tag: str) -> None:
        text = "".join(self.texts.pop())
        is_parent = self.parents.pop()
        if len(self.path) > 1 and not is_parent:
            self._field("/".join(self.path[1:])).add(text)
        self.path.pop()
        if len(self.path) == 1:
            self.stats.records += 1
            if self.max_records is not None and self.stats.records >= self.max_records:
                raise _EnoughRecordsError

    def _field(self, key: str) -> FieldStats:
        # Без setdefault: той створював би новий FieldStats на кожен елемент файла.
        stats = self.stats.fields.get(key)
        if stats is None:
            stats = self.stats.fields[key] = FieldStats(known_category=key in self.categories)
        return stats


def scan_xml(
    stream: IO[bytes], max_records: int | None, categories: frozenset[str] = frozenset()
) -> tuple[XmlStats, int]:
    """Розбирає XML потоком через expat. Повертає статистику і скільки байтів прочитано.

    categories — шляхи полів-довідників, чиї значення показуємо без перевірки на ПІБ.
    """
    stats = XmlStats()
    walker = _XmlWalker(stats, max_records, categories)
    parser = expat.ParserCreate()
    # Зовнішні сутності expat і так не вантажить; параметричні сутності DTD теж не потрібні.
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.XmlDeclHandler = walker.declaration
    parser.StartElementHandler = walker.start
    parser.EndElementHandler = walker.end
    parser.CharacterDataHandler = walker.text
    consumed = 0
    try:
        while chunk := stream.read(CHUNK_BYTES):
            consumed += len(chunk)
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    except _EnoughRecordsError:
        stats.complete = False
    except expat.ExpatError as error:
        stats.complete, stats.error = False, str(error)
    return stats, consumed
