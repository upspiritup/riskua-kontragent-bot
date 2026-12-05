"""Спільне для всіх наборів: файл на data.gov.ua, завантаження, запис у базу, журнал.

Алгоритм — архітектура, розділ «Алгоритм завантаження набору»: файл не змінився — вихід;
інакше завантаження на диск, розбір потоком, COPY у проміжні таблиці, перевірка кількості
рядків і підміна робочих таблиць в одній транзакції. Кожен запуск лишає рядок у dataset_runs.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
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

# Рядок набору: назва робочої таблиці і значення в порядку її колонок.
type Row = tuple[str, Sequence[object]]


class IngestError(Exception):
    """Завантаження не можна почати або продовжити: файла немає, місця мало."""


@dataclass(frozen=True, slots=True)
class Dataset:
    """Набір на data.gov.ua: де лежить файл, у які таблиці йде і як розбирається.

    Перша таблиця — головна: за кількістю її рядків перевіряється поріг MIN_ROW_SHARE.
    """

    key: str
    package_id: str
    resource_name: str
    tables: tuple[Table, ...]
    parse: Callable[[Path], Iterable[Row]]


@dataclass(frozen=True, slots=True)
class Resource:
    """Файл набору з метаданих CKAN. fingerprint — чи той самий це файл, що й минулого разу."""

    url: str
    modified: datetime | None
    fingerprint: str


@dataclass(frozen=True, slots=True)
class Context:
    """Куди писати і чим завантажувати."""

    database_url: str
    workdir: Path
    http: HttpClient


def normalize_edrpou(value: str | None) -> str | None:
    """Код ЄДРПОУ з файла: лише цифри; коротший за 8 доповнюється нулями зліва."""
    value = (value or "").strip()
    return value.zfill(EDRPOU_LENGTH) if value.isdigit() else None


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
    found = []
    for raw in package.get("resources") or []:
        if resource_stem(str(raw.get("name") or "")) == resource_stem(name) and raw.get("url"):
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
    return pick_resource(package, dataset.resource_name)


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


async def _load(conn: Connection, dataset: Dataset, context: Context) -> RunResult:
    """Кроки алгоритму; повертає результат для журналу."""
    resource = await find_resource(context.http, dataset)
    source = RunResult("running", None, resource.url, resource.modified, resource.fingerprint)
    previous = last_loaded(conn, dataset.key)
    if previous is not None and previous.source_hash == resource.fingerprint:
        return replace(source, status="unchanged")
    context.workdir.mkdir(parents=True, exist_ok=True)
    require_free_space(context.workdir)
    path = context.workdir / f"{dataset.key}-{dataset.resource_name}"
    log.info("ingest_download", extra={"dataset": dataset.key, "url": resource.url})
    await context.http.download(resource.url, path)
    create_staging(conn, dataset.tables)
    try:
        # Розбір — хвилини роботи процесора: в окремому потоці, щоб не тримати цикл подій.
        counts = await asyncio.to_thread(_copy, context.database_url, dataset, path)
        rows = counts[dataset.tables[0].name]
        minimum = max(1, int(previous.row_count * MIN_ROW_SHARE)) if previous else 1
        if rows < minimum:
            # Сповіщення адміну — завдання 1.10; поки що помилка в журналі й код виходу.
            log.error("ingest_rejected", extra={"dataset": dataset.key, "rows": rows})
            return replace(source, status="rejected", row_count=rows)
        replace_tables(conn, dataset.tables)
    finally:
        drop_staging(conn, dataset.tables)
    path.unlink(missing_ok=True)
    return replace(source, status="loaded", row_count=rows)


def _copy(database_url: str, dataset: Dataset, path: Path) -> dict[str, int]:
    """Розбір файла потоком просто в COPY; повертає кількість рядків кожної таблиці."""
    with copy_into_staging(database_url, dataset.tables) as writer:
        for table, values in dataset.parse(path):
            writer.write(table, values)
    return writer.counts
