"""Тести riskua/ingest/finstat.py: фінзвітність Держстату -> finstat_reports.

Зразки звітів — tests/fixtures/finstat/<форма>.xml (вигадані, у структурі справжніх). Архів
року тест складає сам, як у Держстату: по вкладеному архіву на форму, у ньому — XML звітів.
"""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest

from riskua.clock import KYIV
from riskua.db.migrate import apply_pending, discover
from riskua.http.client import HttpClient
from riskua.ingest.base import CKAN_PACKAGE, Context, IngestError, run
from riskua.ingest.finstat import (
    FINSTAT,
    REPORTS,
    Counts,
    amount,
    filed_at,
    filled_on,
    form_of,
    parse_archive,
    parse_number,
    pick_latest_year,
    read_tags,
    report_row,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "finstat"
FILE_URL = "https://data.gov.ua/files/fin_zvit_2025.zip"
RESOURCE_2025 = (
    "Фінансова звітність підприємств за 2025 рік (подана у період з 2026-01-01 по 2026-12-15)"
)


def sample(form: str) -> bytes:
    return (FIXTURES / f"{form}.xml").read_bytes()


def true_cp1251(form: str) -> bytes:
    """Той самий звіт, записаний у windows-1251 насправді, а не лише в оголошенні."""
    return sample(form).decode("utf-8").encode("cp1251")


def report_name(code: str, stamp: str) -> str:
    return f"{code}_000000000000001S000000000000000000001_{stamp}.xml"


def zipped(members: Mapping[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def year_archive(reports: Mapping[str, Mapping[str, bytes]]) -> bytes:
    """Архів року: вкладений архів на кожну форму і опис полів, який не розбираємо."""
    members = {
        f"FG_2026-01-01_2026-12-16_2025_{form}.zip": zipped(files)
        for form, files in reports.items()
    }
    return zipped({**members, "readme.txt": b"not a form"})


BALANCE = report_name("01234567", "2026-02-27_10-15-30")
RESULTS = report_name("01234567", "2026-02-27_10-16-00")
CORRECTION = report_name("01234567", "2026-04-30_09-00-00")
REPORTS_2025 = {
    "S0100115": {BALANCE: sample("S0100115"), "broken.xml": b"<DECLAR><TIN>1", "note.txt": b"x"},
    "S0100215": {RESULTS: sample("S0100215")},
    "S0110014": {report_name("00004567", "2026-03-10_12-00-00"): sample("S0110014")},
    "S0111007": {
        report_name("07654321", "2026-01-20_08-30-00"): true_cp1251("S0111007"),
        report_name("1234567890", "2026-01-21_08-30-00"): sample("S0111007").replace(
            b"<TIN>07654321</TIN>", b"<TIN>1234567890</TIN>"
        ),
    },
    # Примітки (ф. 5) не беремо.
    "S0105009": {report_name("01234567", "2026-02-27_10-17-00"): sample("S0100115")},
}


def row(form: str, member: str, data: bytes) -> dict[str, object]:
    values = report_row(form, member, data, Counts())
    assert values is not None
    return dict(zip(REPORTS.columns, values, strict=True))


def test_pick_latest_year_takes_newest_resource_of_that_year():
    package = {
        "resources": [
            {
                "name": "Фінансова звітність підприємств за 2024 рік (подана …)",
                "url": "https://x/24",
            },
            {"name": RESOURCE_2025, "url": "https://x/old", "last_modified": "2026-11-11T00:00"},
            {"name": RESOURCE_2025, "url": "https://x/new", "last_modified": "2026-12-17T00:00"},
            {"name": "Опис_структури полів до форм Фін_Звітності.zip", "url": "https://x/pdf"},
        ]
    }
    resource = pick_latest_year(package)
    assert resource.url == "https://x/new"
    assert resource.modified == datetime(2026, 12, 17, tzinfo=UTC)


def test_pick_latest_year_without_year_resources_raises():
    with pytest.raises(IngestError, match="resource_not_found: finstat"):
        pick_latest_year({"resources": [{"name": "Опис полів", "url": "https://x"}]})
    with pytest.raises(IngestError, match="finstat 2025"):
        pick_latest_year({"resources": [{"name": RESOURCE_2025, "url": ""}]})


@pytest.mark.parametrize(
    ("name", "form"),
    [
        ("FG_2026-01-01_2026-12-16_2025_S0100115.zip", "S0100115"),
        ("fg_2025_s0111007.ZIP", "S0111007"),
        ("FG_2025_S0105009.zip", None),
        ("FG_2025_S0100115.xml", None),
        ("readme.txt", None),
    ],
)
def test_form_of(name, form):
    assert form_of(name) == form


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("184363", Decimal(184363)),
        ("-12.5", Decimal("-12.5")),
        ("310,5", Decimal("310.5")),
        (" 1 234 ", Decimal(1234)),
        ("", None),
        (None, None),
        ("1E+999", None),
        ("NaN", None),
        ("12.3.4", None),
    ],
)
def test_parse_number(value, expected):
    assert parse_number(value) == expected


def test_filed_at_takes_date_and_time_from_the_name():
    assert filed_at(BALANCE) == datetime(2026, 2, 27, 10, 15, 30, tzinfo=KYIV)
    # Так звалися звіти у 2024 році: лише дата.
    assert filed_at("01234567_XML_2025-03-01.xml") == datetime(2025, 3, 1, tzinfo=KYIV)
    assert filed_at("01234567.xml") is None
    assert filed_at("01234567_1_2026-02-30_10-15-30.xml") is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("27022026", date(2026, 2, 27)), ("31022026", None), ("2026-02-27", None), (None, None)],
)
def test_filled_on(value, expected):
    assert filled_on(value) == expected


def test_full_results_net_is_profit_minus_loss():
    assert amount({"A2350": "", "A2355": "4602"}, ("A2350", "A2355")) == Decimal(-4602)
    assert amount({"A2350": "100", "A2355": "30"}, ("A2350", "A2355")) == Decimal(70)
    assert amount({"A2350": ""}, ("A2350", "A2355")) is None
    assert amount({"A1300": "5"}, ()) is None


def test_read_tags_handles_both_encodings():
    # Оголошено windows-1251, а байти — UTF-8 (з 0x98 у «И»): читаємо як UTF-8.
    assert read_tags(sample("S0110014"))["FIRM_ADR"].startswith("Україна, 61001")
    assert read_tags(true_cp1251("S0111007"))["FIRM_KVEDNM"] == "Вирощування зернових культур"
    assert read_tags(b"<DECLAR><TIN>1") is None
    # Порожній рядок форми (xsi:nil) — порожній текст; непотрібних тегів немає.
    tags = read_tags(sample("S0100215"))
    assert tags is not None
    assert tags["A2350"] == ""
    assert "FIRM_RUK" not in tags
    assert "FIRM_NAME" not in tags


def test_full_balance_row():
    values = row("S0100115", f"S0100115/{BALANCE}", sample("S0100115"))
    assert values == {
        "edrpou": "01234567",
        "report_year": 2025,
        "form": "S0100115",
        "file_name": BALANCE,
        "filed_at": datetime(2026, 2, 27, 10, 15, 30, tzinfo=KYIV),
        "document_number": 2,
        "filled_on": date(2026, 2, 27),
        "kved": "99.99",
        "kved_name": "Вигаданий вид діяльності",
        "legal_form_code": "240",
        "address": "Україна, 01001, місто Київ, вул. Вигадана, буд. 1",
        "katottg": "UA80000000000093317",
        "employees": Decimal(49),
        "assets_start": Decimal(184363),
        "assets_end": Decimal(190000),
        "equity_start": Decimal(-4500),
        "equity_end": Decimal(47144),
        "revenue": None,
        "revenue_previous": None,
        "net_result": None,
        "net_result_previous": None,
    }


def test_full_results_row_has_only_results():
    values = row("S0100215", RESULTS, sample("S0100215"))
    assert values["assets_end"] is None
    assert values["address"] is None
    assert (values["revenue"], values["revenue_previous"]) == (Decimal(165325), Decimal(150100))
    assert (values["net_result"], values["net_result_previous"]) == (Decimal(-4602), Decimal(9608))


def test_small_form_row():
    values = row("S0110014", "report.xml", sample("S0110014"))
    assert values["edrpou"] == "00004567"
    assert values["kved"] == "99,99"
    assert values["filed_at"] is None
    assert values["employees"] == Decimal(2)
    amounts = [values[name] for name in REPORTS.columns[-8:]]
    assert amounts == [
        Decimal("2462.4"),
        Decimal(2100),
        Decimal("310.5"),
        Decimal("300.1"),
        Decimal("4119.0"),
        None,
        Decimal("-12.5"),
        Decimal("3.4"),
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"<TIN>4567</TIN>", b"<TIN>1234567890</TIN>"),
        (b"<PERIOD_YEAR>2025</PERIOD_YEAR>", b'<PERIOD_YEAR xsi:nil="true"/>'),
        (b"<PERIOD_YEAR>2025</PERIOD_YEAR>", b"<PERIOD_YEAR>99999</PERIOD_YEAR>"),
    ],
)
def test_report_without_legal_code_or_year_is_skipped(old, new):
    counts = Counts()
    assert report_row("S0110014", "x.xml", sample("S0110014").replace(old, new), counts) is None
    assert (counts.skipped, counts.reports) == (1, 0)


def test_tin_falls_back_to_firm_code():
    data = sample("S0110014").replace(b"<TIN>4567</TIN>", b"<TIN/>")
    assert row("S0110014", "x.xml", data)["edrpou"] == "00004567"


def test_parse_archive_takes_four_forms(tmp_path, caplog):
    path = tmp_path / "fin_zvit_2025.zip"
    path.write_bytes(year_archive(REPORTS_2025))
    with caplog.at_level(logging.INFO, logger="riskua.ingest.finstat"):
        rows = list(parse_archive(path))
    assert {table for table, _ in rows} == {REPORTS.name}
    assert sorted((values[2], values[0]) for _, values in rows) == [
        ("S0100115", "01234567"),
        ("S0100215", "01234567"),
        ("S0110014", "00004567"),
        ("S0111007", "07654321"),
    ]
    record = caplog.records[-1]
    assert record.getMessage() == "finstat_parsed"
    assert (record.files, record.reports, record.unreadable, record.skipped) == (6, 4, 1, 1)


class Site:
    """data.gov.ua з одним ресурсом фінзвітності; запити запам'ятовує."""

    def __init__(self) -> None:
        self.body = b""
        self.fingerprint = ""
        self.paths: list[str] = []

    def publish(self, reports: Mapping[str, Mapping[str, bytes]], fingerprint: str) -> None:
        self.body, self.fingerprint = year_archive(reports), fingerprint

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if str(request.url).startswith(CKAN_PACKAGE):
            resource = {"name": RESOURCE_2025, "url": FILE_URL, "file_hash_sum": self.fingerprint}
            return httpx.Response(200, json={"result": {"resources": [resource]}})
        return httpx.Response(200, content=self.body)


@pytest.fixture
def database(database_url) -> str:
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_pending(conn, discover())
    return database_url


def load(site: Site, database_url: str, workdir: Path):
    async def go():
        async with HttpClient(
            "mailto:test@example.com", transport=httpx.MockTransport(site)
        ) as http:
            return await run(FINSTAT, Context(database_url, workdir, http))

    return asyncio.run(go())


def reports(database_url: str) -> list[tuple]:
    with psycopg.connect(database_url) as conn:
        return conn.execute(
            "SELECT form, edrpou, filed_at FROM finstat_reports ORDER BY form, filed_at"
        ).fetchall()


@pytest.mark.db
def test_reports_accumulate_across_updates(database, tmp_path):
    site = Site()
    site.publish(REPORTS_2025, "md5-1")
    result = load(site, database, tmp_path)
    assert (result.status, result.row_count) == ("loaded", 4)
    first = reports(database)
    assert len(first) == 4
    # Оновлення: ті самі звіти й виправлений баланс — додається лише він.
    corrected = {
        **REPORTS_2025,
        "S0100115": {BALANCE: sample("S0100115"), CORRECTION: sample("S0100115")},
    }
    site.publish(corrected, "md5-2")
    assert load(site, database, tmp_path).row_count == 5
    balances = [stamp for form, _, stamp in reports(database) if form == "S0100115"]
    assert [stamp.astimezone(KYIV).date() for stamp in balances] == [
        date(2026, 2, 27),
        date(2026, 4, 30),
    ]
    # Після Нового року в ресурсі лише пізні подання: таблиця не меншає.
    late = {"S0111007": {report_name("07654321", "2027-01-15_08-00-00"): sample("S0111007")}}
    site.publish(late, "md5-3")
    assert (load(site, database, tmp_path).status, len(reports(database))) == ("loaded", 6)
    assert list(tmp_path.iterdir()) == []
