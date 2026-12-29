"""Спільне для всіх наборів: файл на data.gov.ua чи в папці власника, запис у базу, журнал.

Алгоритм — архітектура, розділ «Алгоритм завантаження набору»: файл не змінився — вихід;
інакше завантаження на диск, розбір потоком, COPY у проміжні таблиці, перевірка кількості
рядків і підміна робочих таблиць в одній транзакції. Кожен запуск лишає рядок у dataset_runs.
Набір, якого сервер не може завантажити сам (АМКУ), бере файли з папки власника (Inbox).
Набір, що накопичується (фінзвітність), робочих таблиць не підміняє, а лише доповнює. Набір
з прямою адресою, без метаданих data.gov.ua (реєстр НАЗК), упізнається за вмістом файла: чи
він змінився, видно лише після завантаження.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

from riskua.db.datasets import (
    Connection,
    RunResult,
    Table,
    connect,
    copy_into_staging,
    create_staging,
    drop_staging,
    finish_run,
    last_loaded,
    replace_tables,
    start_run,
)
from riskua.http.client import HttpClient
from riskua.http.limits import DOWNLOAD_READ_TIMEOUT

if sys.platform != "win32":
    # Модуля resource у Windows немає; пам'ять міряємо лише на сервері.
    import resource as rusage

log = logging.getLogger(__name__)

CKAN_PACKAGE = "https://data.gov.ua/api/3/action/package_show"
# Нових рядків має бути не менше цієї частки від минулого завантаження (правила, розділ 6):
# різке падіння — це обрізаний файл або зміна формату, а не зникнення компаній.
MIN_ROW_SHARE = 0.9
# Вільного місця перед запуском (правила, розділ 6): архів, проміжні таблиці й WAL бази.
MIN_FREE_BYTES = 10 * 1024**3
# Текст помилки в журналі завантажень: досить, щоб зрозуміти причину.
ERROR_MAX_CHARS = 500
# Частина кодів у наборах без провідних нулів (docs/sources/edr.md): доповнюємо до 8 цифр.
EDRPOU_LENGTH = 8
# Код юрособи — 8 цифр, зрідка 9; 10 цифр — податковий номер людини (ФОП), такий запис не беремо.
MAX_LEGAL_CODE_LENGTH = 9
# Тимчасові файли Excel і приховані файли в папці власника — не файли набору.
SKIPPED_PREFIXES = ("~$", ".")

# Рядок набору: назва робочої таблиці і значення в порядку її колонок.
type Row = tuple[str, Sequence[object]]


class IngestError(Exception):
    """Завантаження не можна почати або продовжити: файла немає, місця мало."""


@dataclass(frozen=True, slots=True)
class Inbox:
    """Файли набору кладе власник у папку на сервері: <RISKUA_INBOX_DIR>/<ключ набору>/.

    Так вантажиться набір, якого сервер не може завантажити сам (АМКУ). Кроки 1–2 алгоритму
    замінює папка: відбиток — хеш вмісту файлів (перейменування нічого не змінює), «станом на» —
    найновіша з дат, які as_of читає з самих файлів. Файли власника лишаються на місці.
    """

    suffix: str
    as_of: Callable[[Path], date]


@dataclass(frozen=True, slots=True)
class Dataset:
    """Набір: звідки береться файл, у які таблиці йде і як розбирається.

    Файл на data.gov.ua задають package_id і resource_name (або pick, якщо назва ресурсу
    змінюється з кожним оновленням), файли від власника — inbox, файл за прямою адресою — url.
    Перша таблиця — головна: за кількістю її рядків перевіряється поріг MIN_ROW_SHARE.
    accumulate — набір, що накопичується: рядки лише додаються, тож порогу немає
    (docs/decisions.md, 29.12.2026). read_timeout — для джерела, що довго готує відповідь.
    """

    key: str
    tables: tuple[Table, ...]
    parse: Callable[[Path], Iterable[Row]]
    package_id: str = ""
    resource_name: str = ""
    inbox: Inbox | None = None
    pick: Callable[[Mapping[str, Any]], Resource] | None = None
    accumulate: bool = False
    url: str = ""
    read_timeout: float = DOWNLOAD_READ_TIMEOUT

    def __post_init__(self) -> None:
        sources = (bool(self.package_id), self.inbox is not None, bool(self.url))
        if sum(sources) != 1:
            raise ValueError(f"dataset_source: {self.key} needs one of package_id, inbox, url")


@dataclass(frozen=True, slots=True)
class Resource:
    """Файл набору з метаданих CKAN. fingerprint — чи той самий це файл, що й минулого разу."""

    url: str
    modified: datetime | None
    fingerprint: str


@dataclass(frozen=True, slots=True)
class Context:
    """Куди писати, чим завантажувати і де папка з файлами від власника.

    source_file — файл набору на диску замість data.gov.ua: збережена копія, якої в джерелі
    вже немає.
    """

    database_url: str
    workdir: Path
    http: HttpClient
    inbox: Path | None = None
    source_file: Path | None = None


def normalize_edrpou(value: str | None) -> str | None:
    """Код ЄДРПОУ з файла: лише цифри; коротший за 8 доповнюється нулями зліва."""
    value = (value or "").strip()
    return value.zfill(EDRPOU_LENGTH) if value.isdigit() else None


def legal_code(value: str) -> str | None:
    """Код ЄДРПОУ юрособи або None: порожньо, не цифри чи податковий номер людини."""
    code = normalize_edrpou(value)
    return code if code is not None and len(code) <= MAX_LEGAL_CODE_LENGTH else None


def resource_stem(name: str) -> str:
    """Назва ресурсу без регістру й розширення: у метаданих буває і «назва», і «назва.zip»."""
    name = name.strip().lower()
    head, dot, _ = name.rpartition(".")
    return head if dot else name


def parse_ckan_time(value: object) -> datetime | None:
    """Час із метаданих CKAN: ISO без поясу, насправді UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def pick_resource(package: Mapping[str, Any], name: str) -> Resource:
    """Найновіший ресурс із такою назвою: після оновлення набору старі ресурси лишаються."""
    wanted = resource_stem(name)
    resources = package.get("resources") or []
    named = [raw for raw in resources if resource_stem(str(raw.get("name") or "")) == wanted]
    return newest_resource(named, name)


def newest_resource(candidates: Iterable[Mapping[str, Any]], name: str) -> Resource:
    """Найновіший за датою зміни з ресурсів-кандидатів; name — для помилки, якщо їх немає."""
    found = []
    for raw in candidates:
        if raw.get("url"):
            modified = parse_ckan_time(raw.get("last_modified") or raw.get("created"))
            # Хеш у метаданих є не завжди; тоді той самий файл — та сама адреса і дата.
            fingerprint = raw.get("file_hash_sum") or f"{raw['url']}|{modified}"
            found.append(Resource(str(raw["url"]), modified, str(fingerprint)))
    if not found:
        raise IngestError(f"resource_not_found: {name}")
    oldest = datetime.min.replace(tzinfo=UTC)
    return max(found, key=lambda resource: resource.modified or oldest)


async def find_resource(http: HttpClient, dataset: Dataset) -> Resource:
    """Метадані набору з data.gov.ua -> файл, який треба завантажити."""
    response = await http.get(CKAN_PACKAGE, params={"id": dataset.package_id})
    package = response.json().get("result") if response.found else None
    if not isinstance(package, dict):
        raise IngestError(f"package_not_found: {dataset.package_id}")
    if dataset.pick is not None:
        return dataset.pick(package)
    return pick_resource(package, dataset.resource_name)


def inbox_files(folder: Path, suffix: str) -> list[Path]:
    """Файли набору в папці власника за розширенням, у сталому порядку."""
    if not folder.is_dir():
        raise IngestError(f"inbox_missing: {folder}")
    files = sorted(
        path
        for path in folder.iterdir()
        if path.is_file()
        and path.suffix.lower() == suffix
        and not path.name.startswith(SKIPPED_PREFIXES)
    )
    if not files:
        raise IngestError(f"inbox_empty: {folder}")
    return files


def describe_inbox(folder: Path, inbox: Inbox) -> Resource:
    """Файли в папці власника -> відбиток їхнього вмісту і дата найновішого знімка."""
    files = inbox_files(folder, inbox.suffix)
    digests = []
    for path in files:
        with path.open("rb") as file:
            digests.append(hashlib.file_digest(file, "sha256").hexdigest())
    fingerprint = hashlib.sha256(" ".join(sorted(digests)).encode()).hexdigest()
    newest = max(inbox.as_of(path) for path in files)
    # Дата без часу — північ UTC: тоді source_modified_at::date у базі дає той самий день.
    return Resource(str(folder), datetime.combine(newest, time(), UTC), fingerprint)


def describe_file(path: Path) -> Resource:
    """Файл набору на диску -> відбиток і дата зміни файла.

    Відбиток — MD5, як file_hash_sum у метаданих data.gov.ua: тоді копія і файл у джерелі —
    той самий файл, і наступний запуск за розкладом не завантажує його вдруге.
    """
    if not path.is_file():
        raise IngestError(f"file_missing: {path}")
    with path.open("rb") as file:
        fingerprint = hashlib.file_digest(file, "md5").hexdigest()
    modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return Resource(str(path), modified, fingerprint)


def require_free_space(folder: Path, minimum: int = MIN_FREE_BYTES) -> None:
    """Завантаження не стартує, якщо диск майже заповнений: база на тому самому диску."""
    free = shutil.disk_usage(folder).free
    if free < minimum:
        raise IngestError(f"low_disk: {free // 1024**2} MB free")


def peak_memory_mb() -> int | None:
    """Найбільша пам'ять процесу за весь запуск, МБ (Linux). Межа — 500 МБ (правила, розділ 6)."""
    if sys.platform == "win32":
        return None
    return rusage.getrusage(rusage.RUSAGE_SELF).ru_maxrss // 1024


async def run(dataset: Dataset, context: Context) -> RunResult:
    """Одне завантаження набору від початку до запису в журнал; помилка — статус failed."""
    with connect(context.database_url) as conn:
        run_id = start_run(conn, dataset.key)
        try:
            result = await _load(conn, dataset, context)
        except Exception as error:
            text = f"{type(error).__name__}: {error}"[:ERROR_MAX_CHARS]
            finish_run(conn, run_id, RunResult("failed", error=text))
            raise
        finish_run(conn, run_id, result)
    extra = {"dataset": dataset.key, "status": result.status, "rows": result.row_count}
    log.info("ingest_finished", extra={**extra, "peak_memory_mb": peak_memory_mb()})
    return result


async def _locate(dataset: Dataset, context: Context) -> tuple[Resource, Path | None]:
    """Крок 1: який файл зараз у джерелі; для файлів на диску — ще й шлях до них."""
    if context.source_file is not None:
        return describe_file(context.source_file), context.source_file
    if dataset.url:
        # Метаданих немає: відбиток — SHA-256 файла, його знаємо лише після завантаження.
        return Resource(dataset.url, None, ""), None
    if dataset.inbox is None:
        return await find_resource(context.http, dataset), None
    if context.inbox is None:
        raise IngestError(f"inbox_not_configured: {dataset.key}")
    folder = context.inbox / dataset.key
    return describe_inbox(folder, dataset.inbox), folder


async def _download(dataset: Dataset, context: Context, resource: Resource) -> Path:
    """Крок 2 для data.gov.ua: файл на диск."""
    path = context.workdir / f"{dataset.key}-{dataset.resource_name or 'source'}"
    log.info("ingest_download", extra={"dataset": dataset.key, "url": resource.url})
    await context.http.download(resource.url, path, read_timeout=dataset.read_timeout)
    return path


async def _load(conn: Connection, dataset: Dataset, context: Context) -> RunResult:
    """Кроки алгоритму; повертає результат для журналу."""
    resource, local = await _locate(dataset, context)
    source = RunResult("running", None, resource.url, resource.modified, resource.fingerprint)
    previous = last_loaded(conn, dataset.key)
    if previous is not None and previous.source_hash == resource.fingerprint:
        return replace(source, status="unchanged")
    context.workdir.mkdir(parents=True, exist_ok=True)
    require_free_space(context.workdir)
    # Файли на диску розбираємо на місці: завантажувати нічого.
    path = local if local is not None else await _download(dataset, context, resource)
    if not resource.fingerprint:
        with path.open("rb") as file:
            source = replace(source, source_hash=hashlib.file_digest(file, "sha256").hexdigest())
        if previous is not None and previous.source_hash == source.source_hash:
            path.unlink(missing_ok=True)
            return replace(source, status="unchanged")
    create_staging(conn, dataset.tables)
    try:
        # Розбір — хвилини роботи процесора: в окремому потоці, щоб не тримати цикл подій.
        counts = await asyncio.to_thread(_copy, context.database_url, dataset, path)
        rows = counts[dataset.tables[0].name]
        minimum = 1
        if previous is not None and not dataset.accumulate:
            minimum = max(1, int(previous.row_count * MIN_ROW_SHARE))
        if rows < minimum:
            # Код виходу 2: сповіщення адміну шле обгортка розкладу (deploy/ingest-cron.sh).
            log.error("ingest_rejected", extra={"dataset": dataset.key, "rows": rows})
            return replace(source, status="rejected", row_count=rows)
        replace_tables(conn, dataset.tables, accumulate=dataset.accumulate)
    finally:
        drop_staging(conn, dataset.tables)
    if local is None:
        # Файли власника і збережені копії не видаляємо: вони його, контейнер їх лише читає.
        path.unlink(missing_ok=True)
    return replace(source, status="loaded", row_count=rows)


def _copy(database_url: str, dataset: Dataset, path: Path) -> dict[str, int]:
    """Розбір файла потоком просто в COPY; повертає кількість рядків кожної таблиці."""
    with copy_into_staging(database_url, dataset.tables) as writer:
        for table, values in dataset.parse(path):
            writer.write(table, values)
    return writer.counts
