"""Розвідка наборів даних (завдання 0.2): що насправді лежить у джерелах і чи вони живі.

Запускається на сервері: data.gov.ua та інші державні сайти із середовища розробки
недоступні. Звіт у Markdown іде в stdout, хід роботи — у stderr:

    docker build -f deploy/Dockerfile -t riskua:latest .
    docker run --rm -v "$PWD/scripts:/srv/riskua/scripts:ro" riskua:latest \\
        python scripts/probe_dataset.py > probe-report.md

Без аргументів — усі набори; --metadata-only — лише метадані й доступність сайтів.
Персональні дані у звіт не потрапляють: значення маскуються (див. probe_stats.py).
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import sys
import tempfile
import time
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from probe_files import Limits, describe_file, progress
from probe_report import cell, human_size, number
from riskua import clock
from riskua.config import load_settings
from riskua.http.client import HttpClient, SourceUnavailableError, user_agent
from riskua.logs import setup_logging

CKAN_PACKAGE = "https://data.gov.ua/api/3/action/package_show"
DATASET_PAGE = "https://data.gov.ua/dataset/{}"
# Без --full читаємо стільки: досить, щоб побачити всі поля й оцінити повний обсяг.
DEFAULT_MAX_ROWS = 2_000_000
DEFAULT_MAX_RECORDS = 500_000
RESOURCES_SHOWN = 12
# Запас вільного місця понад розмір файла: розвідка не має заповнити диск сервера.
DISK_RESERVE_BYTES = 2 * 1024**3
# Заявлена на data.gov.ua частота оновлення -> днів між оновленнями.
FREQUENCY_DAYS = {
    "immediately after making changes": 1,
    "once a day": 1,
    "once a week": 7,
    "once a month": 31,
    "once a quarter": 92,
    "once a half year": 183,
    "once a year": 366,
}
# Набір застарів, якщо старший за два періоди оновлення (правила, розділ 6).
STALE_PERIODS = 2


@dataclass(frozen=True, slots=True)
class Target:
    """Набір на data.gov.ua.

    resources — назви ресурсів, які треба завантажити й розібрати; categories — колонки CSV
    чи шляхи XML, відомі як довідники: їхні значення показуємо без перевірки на ПІБ.
    """

    key: str
    title: str
    dataset_id: str
    resources: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()


TARGETS = (
    Target(
        "edr",
        "ЄДР: юридичні особи",
        "03cc1239-3988-4451-aa0d-aadb77448714",
        ("UO_schema.zip", "UO.zip"),
        ("SUBJECT/OPF",),
    ),
    Target(
        "debtors",
        "Єдиний реєстр боржників",
        "506734bf-2480-448c-a2b4-90b6d06df11e",
        ("erb",),
        ("VD_CAT",),
    ),
    Target(
        "finstat",
        "Фінансова звітність підприємств, Держстат",
        "7436ae83-dfc1-4836-9962-8af3e831c522",
        ("опис_структури", "за 2024 рік"),
    ),
    Target("tax_debt", "Податковий борг", "0e347d45-4db5-44ee-a14a-533d7cf17d7b"),
    Target("vat", "Реєстр платників ПДВ", "db391c93-1e68-43c9-bd85-7c6a8427b114"),
    Target("esv", "Борг зі сплати ЄСВ", "8e7a4472-a010-4656-bfe9-60959ba5209d"),
    Target(
        "tax_installments", "Розстрочення податкового боргу", "6d7a0f6b-3ff5-4f6f-be0f-437e66081719"
    ),
    Target("budget_subsidy", "Бюджетна дотація", "9755f3b0-1db0-4edf-b76c-456a62a727f9"),
)

# Сайти, до яких звертатиметься бот: чи пускають вони сервер (частина .gov.ua закрита
# для закордонних адрес) і чи потрібен ключ API.
PROBE_URLS = (
    "https://data.gov.ua/",
    "https://api-drs.nsdc.gov.ua/v2/subjects?subjectType=legal",
    "https://drs.nsdc.gov.ua/",
    "https://public.api.openprocurement.org/api/2.5/tenders?limit=1",
    "https://prozorro.gov.ua/",
    "https://amcu.gov.ua/",
    "https://usr.minjust.gov.ua/",
    "https://erb.minjust.gov.ua/",
)


@dataclass(frozen=True, slots=True)
class Resource:
    """Ресурс набору з метаданих CKAN."""

    name: str
    format: str
    size: int | None
    modified: datetime | None
    url: str
    hash_sum: str | None


@dataclass(frozen=True, slots=True)
class Options:
    """Що й скільки розбирати і куди завантажувати."""

    limits: Limits
    metadata_only: bool
    workdir: Path


def emit(lines: Sequence[str]) -> None:
    """Розділ звіту одразу в stdout: якщо щось упаде, готові розділи лишаться у файлі."""
    print("\n".join(lines), end="\n\n", flush=True)


def parse_time(value: object) -> datetime | None:
    """Час із метаданих CKAN: ISO без поясу, насправді UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def parse_resource(raw: dict[str, Any]) -> Resource:
    """Ресурс із JSON CKAN; розмір — size, а якщо його немає — file_size."""
    size = str(raw.get("size") or raw.get("file_size") or "")
    return Resource(
        name=str(raw.get("name") or ""),
        format=str(raw.get("format") or ""),
        size=int(size) if size.isdigit() else None,
        modified=parse_time(raw.get("last_modified") or raw.get("created")),
        url=str(raw.get("url") or ""),
        hash_sum=str(raw.get("file_hash_sum") or raw.get("hash") or "") or None,
    )


def newest_first(resources: list[Resource]) -> list[Resource]:
    oldest = datetime.min.replace(tzinfo=UTC)
    return sorted(resources, key=lambda resource: resource.modified or oldest, reverse=True)


def select(resources: list[Resource], wanted: tuple[str, ...]) -> list[Resource]:
    """Для кожної назви — найновіший ресурс: спершу точний збіг назви, далі входження."""
    chosen = []
    for pattern in (name.lower() for name in wanted):
        exact = [r for r in resources if r.name.lower() == pattern]
        loose = [r for r in resources if pattern in r.name.lower() or pattern in r.url.lower()]
        if matches := newest_first(exact or loose):
            chosen.append(matches[0])
    return chosen


def freshness(frequency: str | None, newest: datetime | None, now: datetime) -> str:
    """Чи оновлюється набір так, як заявлено."""
    if newest is None:
        return "дата зміни ресурсів невідома"
    age = (now - newest).days
    text = f"найновіший ресурс змінено {newest:%Y-%m-%d} ({age} дн. тому)"
    days = FREQUENCY_DAYS.get((frequency or "").strip().lower())
    if days is None:
        return f"{text}, частота не вказана: «{frequency or '—'}»"
    verdict = "**застарів**" if age > STALE_PERIODS * days else "свіжий"
    return f"{text}, заявлено «{frequency}» — {verdict}"


def metadata_lines(target: Target, package: dict[str, Any], now: datetime) -> list[str]:
    """Розділ про набір: назва, видавець, свіжість, ресурси."""
    resources = newest_first([parse_resource(raw) for raw in package.get("resources", [])])
    newest = resources[0].modified if resources else None
    organization = (package.get("organization") or {}).get("title", "—")
    lines = [
        f"## {target.key} — {target.title}",
        "",
        f"Набір «{package.get('title', '—')}» ({organization}): "
        f"{DATASET_PAGE.format(target.dataset_id)}",
        f"Оновлення: {freshness(package.get('update_frequency'), newest, now)}.",
        "",
        "| Ресурс | Формат | Розмір | Змінено | Хеш у метаданих |",
        "| --- | --- | ---: | --- | --- |",
    ]
    for resource in resources[:RESOURCES_SHOWN]:
        modified = f"{resource.modified:%Y-%m-%d}" if resource.modified else "—"
        parts = (resource.name, resource.format, human_size(resource.size), modified)
        lines.append("| " + " | ".join(cell(part) for part in parts) + f" | {_has(resource)} |")
    if len(resources) > RESOURCES_SHOWN:
        lines.append(f"\nЩе ресурсів: {len(resources) - RESOURCES_SHOWN} (старіші).")
    return lines


def _has(resource: Resource) -> str:
    return "є" if resource.hash_sum else "немає"


def local_name(target: Target, resource: Resource) -> str:
    """Безпечне ім'я файла на диску з кінця URL."""
    tail = re.sub(r"[^A-Za-z0-9._-]", "_", resource.url.rsplit("/", 1)[-1]) or "resource"
    return f"{target.key}-{tail}"


async def probe_resource(
    http: HttpClient, target: Target, resource: Resource, options: Options
) -> list[str]:
    """Завантаження одного ресурсу і розбір файла; файл після розбору видаляється."""
    lines = [f"### {resource.name}", ""]
    free = shutil.disk_usage(options.workdir).free
    if resource.size and free < resource.size + DISK_RESERVE_BYTES:
        return [*lines, f"Пропущено: вільно {human_size(free)}, файл {human_size(resource.size)}."]
    path = options.workdir / local_name(target, resource)
    progress(f"завантажую {resource.name} ({human_size(resource.size)})…")
    started = time.monotonic()
    download = await http.download(resource.url, path)
    seconds = time.monotonic() - started
    headers = download.headers
    lines.append(
        f"Завантажено {human_size(download.size)} за {seconds:.0f} с; "
        f"Content-Type: {headers.get('Content-Type', '—')}; ETag: {headers.get('ETag', '—')}; "
        f"Last-Modified: {headers.get('Last-Modified', '—')}."
    )
    try:
        limits = replace(options.limits, categories=frozenset(target.categories))
        return [*lines, "", *describe_file(path, limits)]
    finally:
        path.unlink(missing_ok=True)


async def probe_target(
    http: HttpClient, target: Target, options: Options, now: datetime
) -> list[str]:
    """Розділ звіту про один набір: метадані, далі — вибрані ресурси."""
    progress(f"{target.key}: метадані…")
    title = f"## {target.key} — {target.title}"
    try:
        response = await http.get(CKAN_PACKAGE, params={"id": target.dataset_id})
        package = response.json().get("result") if response.found else None
    except (SourceUnavailableError, ValueError) as error:
        return [title, "", f"Метадані недоступні: {error}."]
    if not isinstance(package, dict):
        return [
            title,
            "",
            f"Набору {target.dataset_id} на data.gov.ua немає (HTTP {response.status}).",
        ]
    lines = metadata_lines(target, package, now)
    if options.metadata_only:
        return lines
    resources = [parse_resource(raw) for raw in package.get("resources", [])]
    for resource in select(resources, target.resources):
        try:
            lines += ["", *await probe_resource(http, target, resource, options)]
        except (SourceUnavailableError, OSError, zipfile.BadZipFile, ValueError) as error:
            lines += ["", f"### {resource.name}", "", f"Не вдалося: {error}."]
    return lines


async def check_urls(http: HttpClient, urls: Sequence[str]) -> list[str]:
    """Чи відповідають сайти серверу і що саме."""
    lines = ["## Доступність сайтів", "", "| Адреса | Результат |", "| --- | --- |"]
    for url in urls:
        progress(f"перевіряю {url}…")
        try:
            response = await http.get(url)
            result = f"HTTP {response.status}, {human_size(len(response.content))}"
        except SourceUnavailableError as error:
            result = f"недоступно: {error.reason}"
        lines.append(f"| {url} | {result} |")
    return lines


def header(options: Options, contact: str, now: datetime) -> list[str]:
    """Шапка звіту: коли, ким і в якому обсязі."""
    if options.metadata_only:
        scope = "лише метадані й доступність сайтів"
    elif options.limits.max_rows is None:
        scope = "усі рядки й записи"
    else:
        scope = f"CSV — до {number(options.limits.max_rows)} рядків, XML — до "
        scope += f"{number(options.limits.max_records or 0)} записів"
    return [
        "# Розвідка наборів даних RiskUA (завдання 0.2)",
        "",
        f"Час: {now:%Y-%m-%d %H:%M} UTC · User-Agent: `{user_agent(contact)}` · "
        f"Python {sys.version.split()[0]}",
        f"Обсяг: {scope}.",
        "Значення замасковані (А/а, A/a — літери, 9 — цифри); справжні — лише часті значення "
        "полів-довідників, не схожі на ПІБ, телефон чи податковий номер.",
    ]


async def run(targets: Sequence[Target], options: Options) -> None:
    """Увесь звіт: шапка, доступність сайтів, набори."""
    now = clock.now()
    contact = load_settings().contact
    emit(header(options, contact, now))
    async with HttpClient(contact) as http:
        emit(await check_urls(http, PROBE_URLS))
        for target in targets:
            emit(await probe_target(http, target, options, now))


def parse_args(argv: Sequence[str] | None) -> tuple[list[Target], Options, bool]:
    """Аргументи командного рядка -> набори, параметри і чи створено тимчасову папку."""
    keys = [target.key for target in TARGETS]
    parser = argparse.ArgumentParser(description="Розвідка наборів даних RiskUA (завдання 0.2).")
    parser.add_argument("targets", nargs="*", help=f"набори: {', '.join(keys)}; без них — усі")
    parser.add_argument("--metadata-only", action="store_true", help="лише метадані й сайти")
    parser.add_argument("--full", action="store_true", help="читати файли повністю")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_MAX_ROWS)
    parser.add_argument("--max-records", type=int, default=DEFAULT_MAX_RECORDS)
    parser.add_argument("--workdir", type=Path, help="куди завантажувати (типово — тимчасова)")
    args = parser.parse_args(argv)
    if unknown := sorted(set(args.targets) - set(keys)):
        parser.error(f"невідомі набори: {', '.join(unknown)}")
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="riskua-probe-"))
    limits = Limits(None, None) if args.full else Limits(args.max_rows, args.max_records)
    options = Options(limits, args.metadata_only, workdir)
    chosen = [target for target in TARGETS if not args.targets or target.key in args.targets]
    return chosen, options, args.workdir is None


def main(argv: Sequence[str] | None = None) -> int:
    targets, options, temporary = parse_args(argv)
    # Повтори й недоступність сайтів — рядками JSON у stderr поруч із ходом роботи.
    setup_logging("INFO")
    try:
        asyncio.run(run(targets, options))
    finally:
        if temporary:
            shutil.rmtree(options.workdir, ignore_errors=True)
    progress("готово")
    return 0


if __name__ == "__main__":
    sys.exit(main())
