"""Тести riskua/ingest/__main__.py: повний запуск наборів на синтетичних зразках, коди виходу."""

from __future__ import annotations

import functools
import hashlib
import io
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import sql

from riskua.db.migrate import apply_pending, discover
from riskua.http.client import HttpClient
from riskua.ingest import __main__ as cli
from riskua.ingest.base import CKAN_PACKAGE

FIXTURES = Path(__file__).parents[1] / "fixtures"
SAMPLE = FIXTURES / "edr" / "UO_sample.xml"
DEBTORS_SAMPLE = FIXTURES / "debtors" / "erb_sample.csv"
AMCU_SAMPLES = sorted((FIXTURES / "amcu").glob("*.xlsx"))
BANKRUPTCY_SAMPLE = FIXTURES / "bankruptcy" / "bankruptcy_sample.csv"
FINSTAT_SAMPLE = FIXTURES / "finstat" / "S0100115.xml"
FINSTAT_NAME = "Фінансова звітність підприємств за 2025 рік (подана у період з 2026-01-01 по …)"
NAZK_SAMPLE = FIXTURES / "nazk" / "getAllData_sample.json"
NAZK_URL = "https://corruptinfo.nazk.gov.ua/ep/1.0/corrupt/getAllData"
ZIP_URL = "https://data.gov.ua/files/UO.zip"


def archive(data: bytes, member: str = "UO.xml") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as file:
        file.writestr(member, data)
    return buffer.getvalue()


def first_subject_only(xml: bytes) -> bytes:
    """Зразок, у якому лишився один запис: так виглядав би обрізаний файл."""
    head, _, _ = xml.partition(b"</SUBJECT>")
    return head + b"</SUBJECT>\n</DATA>\n"


class Site:
    """Метадані набору й архів; None — архіву немає (404). Назва ресурсу — як у CKAN."""

    def __init__(self) -> None:
        self.body: bytes | None = None
        self.fingerprint = ""
        self.name = "UO.zip"

    def publish(self, body: bytes | None, fingerprint: str, name: str = "UO.zip") -> None:
        self.body, self.fingerprint, self.name = body, fingerprint, name

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(CKAN_PACKAGE):
            resource = {"name": self.name, "url": ZIP_URL, "file_hash_sum": self.fingerprint}
            return httpx.Response(200, json={"result": {"resources": [resource]}})
        if str(request.url) == ZIP_URL and self.body is not None:
            return httpx.Response(200, content=self.body)
        if str(request.url) == NAZK_URL:
            return httpx.Response(200, content=NAZK_SAMPLE.read_bytes())
        return httpx.Response(404)


@pytest.fixture
def site(monkeypatch, database_url, tmp_path) -> Site:
    """Запуск main() без мережі: HttpClient ходить на підробний сайт, база — тестова схема."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
    site = Site()
    transport = httpx.MockTransport(site)
    monkeypatch.setattr(cli, "HttpClient", functools.partial(HttpClient, transport=transport))
    monkeypatch.setattr(cli, "setup_logging", lambda level: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKUA_DATABASE_URL", database_url)
    return site


def ingest(tmp_path: Path, dataset: str = "edr", *options: str) -> int:
    return cli.main(["run", dataset, "--workdir", str(tmp_path / "work"), *options])


def count(database_url: str, table: str) -> int:
    with psycopg.connect(database_url) as conn:
        query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        return conn.execute(query).fetchall()[0][0]


@pytest.mark.db
def test_edr_is_loaded_then_unchanged(site, database_url, tmp_path):
    site.publish(archive(SAMPLE.read_bytes()), "hash-1")
    assert ingest(tmp_path) == 0
    assert count(database_url, "companies") == 3
    assert count(database_url, "company_persons") == 9
    assert count(database_url, "company_branches") == 2
    with psycopg.connect(database_url) as conn:
        edrpou, capital = conn.execute(
            "SELECT edrpou, authorized_capital FROM companies WHERE record = 1001"
        ).fetchall()[0]
    assert (edrpou, str(capital)) == ("01234567", "10000000.00")
    assert ingest(tmp_path) == 0
    assert count(database_url, "dataset_runs") == 2


@pytest.mark.db
def test_truncated_file_exits_with_two(site, database_url, tmp_path):
    site.publish(archive(SAMPLE.read_bytes()), "hash-1")
    ingest(tmp_path)
    site.publish(archive(first_subject_only(SAMPLE.read_bytes())), "hash-2")
    assert ingest(tmp_path) == 2
    assert count(database_url, "companies") == 3


@pytest.mark.db
def test_debtors_are_loaded_without_people(site, database_url, tmp_path):
    body = archive(DEBTORS_SAMPLE.read_bytes(), "29-ex_csv_erb.csv")
    site.publish(body, "erb-1", name="29-ex_csv_erb.zip")
    assert ingest(tmp_path, "debtors") == 0
    assert count(database_url, "debtor_records") == 6
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "SELECT edrpou, proceeding_number, publisher FROM debtor_records"
            " WHERE edrpou = '00004567'"
        ).fetchall()
        people = conn.execute(
            "SELECT count(*) FROM debtor_records WHERE debtor_name LIKE %s", ("%ІВАН%",)
        ).fetchall()[0][0]
        run = conn.execute("SELECT dataset, status, row_count FROM dataset_runs").fetchall()
    assert rows == [("00004567", "7123", "Господарський суд міста Києва")]
    assert people == 0
    assert run == [("debtors", "loaded", 6)]


@pytest.mark.db
def test_bankruptcy_notices_are_loaded_then_unchanged(site, database_url, tmp_path):
    name = "vidomosti-pro-spravi-pro-bankrutstvo.csv"
    site.publish(BANKRUPTCY_SAMPLE.read_bytes(), "dsa-1", name=name)
    assert ingest(tmp_path, "bankruptcy") == 0
    assert count(database_url, "bankruptcy_notices") == 8
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            "SELECT notice_date, notice_type FROM bankruptcy_notices WHERE edrpou = '07654321'"
        ).fetchall()
        people = conn.execute(
            "SELECT count(*) FROM bankruptcy_notices WHERE firm_name LIKE %s", ("%ІВАН%",)
        ).fetchall()[0][0]
    assert [(str(day), kind) for day, kind in rows] == [
        ("2026-11-05", "Повідомлення про введення процедури санації")
    ]
    assert people == 0
    # Той самий файл — нічого не змінилося.
    assert ingest(tmp_path, "bankruptcy") == 0
    with psycopg.connect(database_url) as conn:
        runs = conn.execute(
            "SELECT status, row_count FROM dataset_runs WHERE dataset = 'bankruptcy'"
            " ORDER BY started_at"
        ).fetchall()
    assert runs == [("loaded", 8), ("unchanged", None)]


@pytest.mark.db
def test_finstat_copy_is_loaded_from_file(site, database_url, tmp_path):
    report = archive(FINSTAT_SAMPLE.read_bytes(), "01234567_1_2026-02-27_10-15-30.xml")
    copy = tmp_path / "riskua-archive" / "fin_zvit_2025.zip"
    copy.parent.mkdir()
    copy.write_bytes(archive(report, "FG_2026-01-01_2026-12-16_2025_S0100115.zip"))
    assert ingest(tmp_path, "finstat", "--file", str(copy)) == 0
    assert count(database_url, "finstat_reports") == 1
    assert copy.exists()
    # Той самий файл у джерелі: file_hash_sum у метаданих — MD5, як у копії.
    md5 = hashlib.md5(copy.read_bytes(), usedforsecurity=False).hexdigest()
    site.publish(copy.read_bytes(), md5, name=FINSTAT_NAME)
    assert ingest(tmp_path, "finstat") == 0
    with psycopg.connect(database_url) as conn:
        runs = conn.execute(
            "SELECT status, row_count, source_url FROM dataset_runs ORDER BY started_at"
        ).fetchall()
    assert runs == [("loaded", 1, str(copy)), ("unchanged", None, ZIP_URL)]


@pytest.mark.db
def test_missing_file_exits_with_one(site, tmp_path):
    assert ingest(tmp_path, "finstat", "--file", str(tmp_path / "nope.zip")) == 1


@pytest.mark.db
def test_failure_exits_with_one(site, tmp_path):
    site.publish(None, "hash-1")
    assert ingest(tmp_path) == 1


@pytest.fixture
def amcu_folder(site, tmp_path, monkeypatch) -> Path:
    """Папка власника: RISKUA_INBOX_DIR/amcu з обома вигаданими знімками."""
    folder = tmp_path / "inbox" / "amcu"
    folder.mkdir(parents=True)
    for path in AMCU_SAMPLES:
        shutil.copy(path, folder / path.name)
    monkeypatch.setenv("RISKUA_INBOX_DIR", str(tmp_path / "inbox"))
    return folder


@pytest.mark.db
def test_amcu_is_loaded_from_the_owner_folder(amcu_folder, database_url, tmp_path):
    assert ingest(tmp_path, "amcu") == 0
    assert count(database_url, "amcu_records") == 15
    with psycopg.connect(database_url) as conn:
        run = conn.execute(
            "SELECT dataset, status, row_count, source_url, source_modified_at FROM dataset_runs"
        ).fetchall()
        rows = conn.execute(
            "SELECT edrpou, decision_number, decision_date, as_of FROM amcu_records"
            " WHERE edrpou = '07654321'"
        ).fetchall()
    newest = datetime(2026, 12, 4, tzinfo=UTC)
    assert run == [("amcu", "loaded", 15, str(amcu_folder), newest)]
    assert [(code, number, str(day), str(as_of)) for code, number, day, as_of in rows] == [
        ("07654321", "451-р", "2023-07-27", "2025-12-31")
    ]
    # Ті самі файли вдруге — нічого не змінилося; файли власника на місці.
    assert ingest(tmp_path, "amcu") == 0
    assert sorted(path.name for path in amcu_folder.iterdir()) == [p.name for p in AMCU_SAMPLES]


@pytest.mark.db
def test_amcu_without_older_snapshot_is_rejected(amcu_folder, database_url, tmp_path):
    assert ingest(tmp_path, "amcu") == 0
    for path in amcu_folder.iterdir():
        if "2025" in path.name:
            path.unlink()
    # Лише новіший знімок: 12 рядків із 15 — менше за 90 %, таблицю не підміняємо.
    assert ingest(tmp_path, "amcu") == 2
    assert count(database_url, "amcu_records") == 15


@pytest.mark.db
def test_amcu_without_inbox_setting_fails(site, monkeypatch, tmp_path):
    monkeypatch.delenv("RISKUA_INBOX_DIR", raising=False)
    assert ingest(tmp_path, "amcu") == 1


@pytest.mark.db
def test_nazk_is_loaded_with_person_key(site, monkeypatch, database_url, tmp_path):
    monkeypatch.setenv("RISKUA_PERSON_KEY", "ab" * 32)
    assert ingest(tmp_path, "nazk") == 0
    assert count(database_url, "nazk_records") == 4


@pytest.mark.db
def test_nazk_without_person_key_fails(site, monkeypatch, database_url, tmp_path):
    monkeypatch.delenv("RISKUA_PERSON_KEY", raising=False)
    assert ingest(tmp_path, "nazk") == 1
    assert count(database_url, "nazk_records") == 0


def test_unknown_dataset_is_rejected(capsys):
    with pytest.raises(SystemExit):
        cli.main(["run", "nope"])
    error = capsys.readouterr().err
    assert "edr" in error
    assert "debtors" in error
    assert "amcu" in error
    assert "bankruptcy" in error
    assert "finstat" in error
    assert "nazk" in error
