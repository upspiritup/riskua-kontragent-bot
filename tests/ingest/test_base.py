"""Тести riskua/ingest/base.py і riskua/db/datasets.py: алгоритм завантаження набору.

Набір підробний — текстовий файл «код;сума;мітки» у дві таблиці, сервер — httpx.MockTransport.
Набір із папки власника — ті самі файли, а дата «станом на» — у назві файла.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import psycopg
import pytest

from riskua.db.datasets import Table
from riskua.db.migrate import apply_pending, discover
from riskua.http.client import HttpClient, SourceUnavailableError
from riskua.ingest import base
from riskua.ingest.base import (
    CKAN_PACKAGE,
    Context,
    Dataset,
    Inbox,
    IngestError,
    Resource,
    Row,
    describe_file,
    describe_inbox,
    find_resource,
    inbox_files,
    legal_code,
    normalize_edrpou,
    parse_ckan_time,
    pick_resource,
    require_free_space,
    resource_stem,
    run,
)

CONTACT = "mailto:test@example.com"
FILE_URL = "https://data.gov.ua/files/items.txt"
ITEMS = Table.of("items", "code amount")
TAGS = Table.of("item_tags", "code tag")
SCHEMA = """
    CREATE TABLE items (code text PRIMARY KEY, amount integer NOT NULL);
    CREATE TABLE item_tags (code text NOT NULL, tag text NOT NULL);
"""


def parse_items(path: Path) -> Iterator[Row]:
    """Рядок «код;сума;мітка,мітка» -> items і item_tags; нерозбірна сума — ValueError."""
    for line in path.read_text(encoding="utf-8").splitlines():
        code, amount, tags = line.split(";")
        yield ITEMS.name, (code, int(amount))
        for tag in filter(None, tags.split(",")):
            yield TAGS.name, (code, tag)


def parse_inbox(folder: Path) -> Iterator[Row]:
    """Усі файли папки власника по черзі."""
    for path in inbox_files(folder, ".txt"):
        yield from parse_items(path)


def parse_codes(path: Path) -> Iterator[Row]:
    """Лише items: таблиця з первинним ключем, тож повтор коду вдруге не додається."""
    return ((table, values) for table, values in parse_items(path) if table == ITEMS.name)


SAMPLE = Dataset(
    "sample", (ITEMS, TAGS), parse_items, package_id="package-1", resource_name="items.txt"
)
GROWING = Dataset(
    "growing",
    (ITEMS,),
    parse_codes,
    package_id="package-1",
    resource_name="items.txt",
    accumulate=True,
)
INBOX = Inbox(".txt", lambda path: date.fromisoformat(path.stem))
OWNER_SAMPLE = Dataset("owner_sample", (ITEMS, TAGS), parse_inbox, inbox=INBOX)
# Файл за прямою адресою, без метаданих data.gov.ua, і повільне джерело (як реєстр НАЗК).
DIRECT = Dataset("direct", (ITEMS, TAGS), parse_items, url=FILE_URL, read_timeout=600.0)


def lines(count: int) -> bytes:
    return "".join(f"c{i};{i};t{i},x\n" for i in range(count)).encode()


class Site:
    """data.gov.ua у мініатюрі: метадані набору й один файл; запити запам'ятовує."""

    def __init__(self) -> None:
        self.resources: list[dict] = []
        self.body: bytes | None = None
        self.paths: list[str] = []
        self.read_timeouts: list[float] = []

    def publish(self, body: bytes | None, fingerprint: str) -> None:
        self.body = body
        self.resources = [
            {"name": "data.csv", "url": "https://data.gov.ua/files/other.csv"},
            {
                "name": "ITEMS.TXT",
                "url": FILE_URL,
                "last_modified": "2026-11-10T12:00:00",
                "file_hash_sum": fingerprint,
            },
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        self.read_timeouts.append(request.extensions["timeout"]["read"])
        if str(request.url).startswith(CKAN_PACKAGE):
            return httpx.Response(200, json={"result": {"resources": self.resources}})
        if str(request.url) == FILE_URL and self.body is not None:
            return httpx.Response(200, content=self.body)
        return httpx.Response(404)


@pytest.fixture
def site() -> Site:
    return Site()


@pytest.fixture
def database(database_url) -> str:
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
        conn.execute(SCHEMA)
    return database_url


def load(
    site: Site,
    database_url: str,
    workdir: Path,
    dataset: Dataset = SAMPLE,
    inbox: Path | None = None,
):
    async def go():
        async with HttpClient(CONTACT, transport=httpx.MockTransport(site)) as http:
            return await run(dataset, Context(database_url, workdir, http, inbox))

    return asyncio.run(go())


def load_copy(site: Site, database_url: str, workdir: Path, copy: Path):
    """Завантаження збереженої копії файла замість data.gov.ua."""

    async def go():
        async with HttpClient(CONTACT, transport=httpx.MockTransport(site)) as http:
            return await run(SAMPLE, Context(database_url, workdir, http, source_file=copy))

    return asyncio.run(go())


def query(database_url: str, sql: str) -> list[tuple]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(sql).fetchall()


def test_pick_resource_takes_newest_with_that_name():
    package = {
        "resources": [
            {"name": "UO.zip", "url": "https://x/old", "last_modified": "2026-10-01T00:00:00"},
            {"name": "UO.zip", "url": "https://x/new", "created": "2026-11-10T00:00:00"},
            {"name": "FOP.zip", "url": "https://x/fop", "last_modified": "2026-12-01T00:00:00"},
            {"name": "UO.zip", "url": "https://x/undated"},
            {"name": "UO.zip", "url": ""},
        ]
    }
    resource = pick_resource(package, "uo.zip")
    assert resource.url == "https://x/new"
    assert resource.modified == datetime(2026, 11, 10, tzinfo=UTC)
    # Хеша в метаданих немає: той самий файл — та сама адреса і дата.
    assert resource.fingerprint == "https://x/new|2026-11-10 00:00:00+00:00"


def test_pick_resource_ignores_extension():
    package = {"resources": [{"name": "29-ex_csv_erb.zip", "url": "https://x/erb"}]}
    assert pick_resource(package, "29-ex_csv_erb").url == "https://x/erb"
    package = {"resources": [{"name": "29-ex_csv_erb", "url": "https://x/erb"}]}
    assert pick_resource(package, "29-ex_csv_erb.zip").url == "https://x/erb"


@pytest.mark.parametrize(
    ("name", "stem"),
    [("UO.zip", "uo"), (" UO_schema.ZIP ", "uo_schema"), ("29-ex_csv_erb", "29-ex_csv_erb")],
)
def test_resource_stem(name, stem):
    assert resource_stem(name) == stem


@pytest.mark.parametrize(
    ("value", "expected"),
    [("123", "00000123"), (" 12345678 ", "12345678"), ("1234567890", "1234567890"), ("", None)],
)
def test_normalize_edrpou(value, expected):
    assert normalize_edrpou(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12345678", "12345678"),
        (" 4567 ", "00004567"),
        ("123456789", "123456789"),
        ("1234567890", None),
        ("", None),
        ("1234567А", None),
    ],
)
def test_legal_code(value, expected):
    assert legal_code(value) == expected


def test_dataset_has_exactly_one_source():
    with pytest.raises(ValueError, match="dataset_source"):
        Dataset("nowhere", (ITEMS,), parse_items)
    with pytest.raises(ValueError, match="dataset_source"):
        Dataset("both", (ITEMS,), parse_items, package_id="package-1", inbox=INBOX)
    with pytest.raises(ValueError, match="dataset_source"):
        Dataset("both", (ITEMS,), parse_items, package_id="package-1", url=FILE_URL)


def test_pick_resource_without_match_raises():
    with pytest.raises(IngestError, match="resource_not_found"):
        pick_resource({"resources": [{"name": "FOP.zip", "url": "https://x"}]}, "UO.zip")
    with pytest.raises(IngestError):
        pick_resource({}, "UO.zip")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-10T12:00:00", datetime(2026, 11, 10, 12, tzinfo=UTC)),
        ("2026-11-10T12:00:00+02:00", datetime(2026, 11, 10, 10, tzinfo=UTC)),
        ("вчора", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_ckan_time(value, expected):
    assert parse_ckan_time(value) == expected


def test_missing_package_raises(site):
    async def go():
        async with HttpClient(
            CONTACT, transport=httpx.MockTransport(lambda r: httpx.Response(404))
        ) as http:
            await find_resource(http, SAMPLE)

    with pytest.raises(IngestError, match="package_not_found"):
        asyncio.run(go())


def test_low_disk_stops_the_run(tmp_path):
    require_free_space(tmp_path, minimum=1)
    with pytest.raises(IngestError, match="low_disk"):
        require_free_space(tmp_path, minimum=1 << 62)


def test_peak_memory_is_measured():
    assert base.peak_memory_mb() > 0


@pytest.mark.db
def test_first_run_loads_both_tables(site, database, tmp_path):
    site.publish(lines(3), "hash-1")
    result = load(site, database, tmp_path)
    assert (result.status, result.row_count, result.source_hash) == ("loaded", 3, "hash-1")
    assert query(database, "SELECT code, amount FROM items ORDER BY code") == [
        ("c0", 0),
        ("c1", 1),
        ("c2", 2),
    ]
    assert query(database, "SELECT count(*) FROM item_tags") == [(6,)]
    runs = query(
        database, "SELECT status, row_count, source_url, source_modified_at FROM dataset_runs"
    )
    assert runs == [("loaded", 3, FILE_URL, datetime(2026, 11, 10, 12, tzinfo=UTC))]
    assert list(tmp_path.iterdir()) == []
    assert query(database, "SELECT to_regclass('items_load')") == [(None,)]


@pytest.mark.db
def test_unchanged_file_is_not_downloaded(site, database, tmp_path):
    site.publish(lines(3), "hash-1")
    load(site, database, tmp_path)
    site.paths.clear()
    result = load(site, database, tmp_path)
    assert result.status == "unchanged"
    assert site.paths == ["/api/3/action/package_show"]
    statuses = query(database, "SELECT status FROM dataset_runs ORDER BY id")
    assert statuses == [("loaded",), ("unchanged",)]


@pytest.mark.db
def test_direct_url_is_recognized_by_content(site, database, tmp_path):
    site.publish(lines(3), "unused")
    digest = hashlib.sha256(lines(3)).hexdigest()
    first = load(site, database, tmp_path, DIRECT)
    assert (first.status, first.row_count, first.source_hash) == ("loaded", 3, digest)
    assert first.source_modified_at is None
    # Той самий вміст: файл завантажено і прибрано, таблиці не чіпали.
    again = load(site, database, tmp_path, DIRECT)
    assert (again.status, again.source_hash) == ("unchanged", digest)
    assert list(tmp_path.iterdir()) == []
    site.publish(lines(4), "unused")
    assert load(site, database, tmp_path, DIRECT).status == "loaded"
    assert query(database, "SELECT count(*) FROM items") == [(4,)]
    # Метаданих data.gov.ua не питали, а повільному джерелу дали довгий таймаут.
    assert set(site.paths) == {"/files/items.txt"}
    assert set(site.read_timeouts) == {600.0}


@pytest.mark.db
def test_sharp_drop_in_rows_keeps_old_tables(site, database, tmp_path):
    site.publish(lines(10), "hash-1")
    load(site, database, tmp_path)
    site.publish(lines(8), "hash-2")
    result = load(site, database, tmp_path)
    assert (result.status, result.row_count) == ("rejected", 8)
    assert query(database, "SELECT count(*) FROM items") == [(10,)]
    assert query(database, "SELECT to_regclass('item_tags_load')") == [(None,)]
    # Відхилений файл лишається на диску, щоб було що роздивитися.
    assert [path.name for path in tmp_path.iterdir()] == ["sample-items.txt"]


@pytest.mark.db
def test_ninety_percent_is_enough_to_replace(site, database, tmp_path):
    site.publish(lines(10), "hash-1")
    load(site, database, tmp_path)
    site.publish(lines(9), "hash-2")
    assert load(site, database, tmp_path).status == "loaded"
    assert query(database, "SELECT count(*) FROM items") == [(9,)]
    assert query(database, "SELECT count(*) FROM item_tags") == [(18,)]


@pytest.mark.db
def test_empty_first_file_is_rejected(site, database, tmp_path):
    site.publish(b"", "hash-1")
    assert load(site, database, tmp_path).status == "rejected"
    assert query(database, "SELECT count(*) FROM items") == [(0,)]


@pytest.mark.db
def test_download_failure_is_recorded(site, database, tmp_path):
    site.publish(None, "hash-1")
    with pytest.raises(SourceUnavailableError):
        load(site, database, tmp_path)
    assert query(database, "SELECT status, error FROM dataset_runs") == [
        ("failed", "SourceUnavailableError: data.gov.ua: http_404")
    ]


@pytest.mark.db
def test_parse_error_keeps_old_data(site, database, tmp_path):
    site.publish(lines(3), "hash-1")
    load(site, database, tmp_path)
    site.publish(lines(3) + b"c9;not-a-number;\n", "hash-2")
    with pytest.raises(ValueError, match="not-a-number"):
        load(site, database, tmp_path)
    assert query(database, "SELECT count(*) FROM items") == [(3,)]
    assert query(database, "SELECT to_regclass('items_load')") == [(None,)]
    statuses = query(database, "SELECT status FROM dataset_runs ORDER BY id")
    assert statuses == [("loaded",), ("failed",)]


@pytest.mark.db
def test_duplicate_key_fails_without_touching_tables(site, database, tmp_path):
    site.publish(lines(3), "hash-1")
    load(site, database, tmp_path)
    site.publish(lines(3) + b"c0;7;\n", "hash-2")
    with pytest.raises(psycopg.errors.UniqueViolation):
        load(site, database, tmp_path)
    assert query(database, "SELECT amount FROM items WHERE code = 'c0'") == [(0,)]
    assert query(database, "SELECT count(*) FROM item_tags") == [(6,)]


def test_inbox_takes_only_files_of_the_dataset(tmp_path):
    (tmp_path / "2026-11-01.txt").write_text("a", encoding="utf-8")
    (tmp_path / "2026-12-01.TXT").write_text("b", encoding="utf-8")
    (tmp_path / "~$2026-12-01.txt").write_text("lock", encoding="utf-8")
    (tmp_path / ".2026-12-02.txt").write_text("hidden", encoding="utf-8")
    (tmp_path / "notes.md").write_text("x", encoding="utf-8")
    (tmp_path / "folder.txt").mkdir()
    names = [path.name for path in inbox_files(tmp_path, ".txt")]
    assert names == ["2026-11-01.txt", "2026-12-01.TXT"]


def test_missing_or_empty_inbox_stops_the_run(tmp_path):
    with pytest.raises(IngestError, match="inbox_missing"):
        inbox_files(tmp_path / "amcu", ".txt")
    (tmp_path / "notes.md").write_text("x", encoding="utf-8")
    with pytest.raises(IngestError, match="inbox_empty"):
        inbox_files(tmp_path, ".txt")


def test_inbox_fingerprint_follows_content_not_names(tmp_path):
    (tmp_path / "2026-11-01.txt").write_bytes(lines(2))
    (tmp_path / "2026-12-01.txt").write_bytes(lines(3))
    first = describe_inbox(tmp_path, INBOX)
    assert first.url == str(tmp_path)
    # «Станом на» — найновіший знімок; без часу, північ UTC.
    assert first.modified == datetime(2026, 12, 1, tzinfo=UTC)
    (tmp_path / "2026-11-01.txt").rename(tmp_path / "2026-10-01.txt")
    assert describe_inbox(tmp_path, INBOX).fingerprint == first.fingerprint
    (tmp_path / "2026-10-01.txt").write_bytes(lines(4))
    assert describe_inbox(tmp_path, INBOX).fingerprint != first.fingerprint


@pytest.mark.db
def test_owner_files_are_loaded_in_place(site, database, tmp_path):
    folder = tmp_path / "inbox" / OWNER_SAMPLE.key
    folder.mkdir(parents=True)
    (folder / "2026-11-01.txt").write_bytes(lines(3))
    work = tmp_path / "work"
    result = load(site, database, work, OWNER_SAMPLE, tmp_path / "inbox")
    assert (result.status, result.row_count) == ("loaded", 3)
    assert result.source_modified_at == datetime(2026, 11, 1, tzinfo=UTC)
    # Нічого не завантажували з мережі, а файли власника лишилися на місці.
    assert site.paths == []
    assert [path.name for path in folder.iterdir()] == ["2026-11-01.txt"]
    assert load(site, database, work, OWNER_SAMPLE, tmp_path / "inbox").status == "unchanged"
    (folder / "2026-12-01.txt").write_bytes(b"c9;9;\n")
    result = load(site, database, work, OWNER_SAMPLE, tmp_path / "inbox")
    assert (result.status, result.row_count) == ("loaded", 4)
    runs = query(database, "SELECT status, source_modified_at::date FROM dataset_runs ORDER BY id")
    assert runs == [
        ("loaded", date(2026, 11, 1)),
        ("unchanged", date(2026, 11, 1)),
        ("loaded", date(2026, 12, 1)),
    ]


@pytest.mark.db
def test_owner_dataset_without_inbox_fails(site, database, tmp_path):
    with pytest.raises(IngestError, match="inbox_not_configured: owner_sample"):
        load(site, database, tmp_path, OWNER_SAMPLE)
    assert query(database, "SELECT status FROM dataset_runs") == [("failed",)]


def test_dataset_pick_chooses_the_resource(site):
    chosen = Resource(FILE_URL, None, "picked")
    dataset = Dataset(
        "picked", (ITEMS,), parse_items, package_id="package-1", pick=lambda _: chosen
    )
    site.publish(lines(1), "hash-1")

    async def go():
        async with HttpClient(CONTACT, transport=httpx.MockTransport(site)) as http:
            return await find_resource(http, dataset)

    assert asyncio.run(go()) == chosen


@pytest.mark.db
def test_accumulating_dataset_only_adds_new_rows(site, database, tmp_path):
    site.publish(lines(10), "hash-1")
    assert load(site, database, tmp_path, GROWING).status == "loaded"
    # Файл поменшав, а сума c0 у ньому інша: нічого не видаляється й не переписується.
    site.publish(b"c0;99;\nc20;20;\n", "hash-2")
    result = load(site, database, tmp_path, GROWING)
    assert (result.status, result.row_count) == ("loaded", 2)
    assert query(database, "SELECT count(*) FROM items") == [(11,)]
    assert query(database, "SELECT amount FROM items WHERE code = 'c0'") == [(0,)]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.db
def test_empty_file_of_accumulating_dataset_is_rejected(site, database, tmp_path):
    site.publish(lines(3), "hash-1")
    load(site, database, tmp_path, GROWING)
    site.publish(b"", "hash-2")
    assert load(site, database, tmp_path, GROWING).status == "rejected"
    assert query(database, "SELECT count(*) FROM items") == [(3,)]


def test_file_fingerprint_is_md5_like_ckan(tmp_path):
    path = tmp_path / "items.txt"
    path.write_bytes(lines(2))
    resource = describe_file(path)
    assert resource.url == str(path)
    assert resource.fingerprint == hashlib.md5(lines(2), usedforsecurity=False).hexdigest()
    with pytest.raises(IngestError, match="file_missing"):
        describe_file(tmp_path / "nope.txt")


@pytest.mark.db
def test_source_file_is_loaded_in_place(site, database, tmp_path):
    copy = tmp_path / "archive" / "items.txt"
    copy.parent.mkdir()
    copy.write_bytes(lines(3))
    work = tmp_path / "work"
    result = load_copy(site, database, work, copy)
    assert (result.status, result.row_count, result.source_url) == ("loaded", 3, str(copy))
    # Нічого не завантажували з мережі, а копія лишилася на місці.
    assert site.paths == []
    assert copy.read_bytes() == lines(3)
    # Той самий файл у джерелі (file_hash_sum — його MD5) уже завантажено.
    site.publish(lines(3), hashlib.md5(lines(3), usedforsecurity=False).hexdigest())
    assert load(site, database, work).status == "unchanged"
