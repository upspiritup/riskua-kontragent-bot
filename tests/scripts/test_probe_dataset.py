"""Тести scripts/probe_dataset.py: метадані CKAN, свіжість, вибір ресурсів і звіт без мережі."""

from __future__ import annotations

import io
import zipfile
from collections import namedtuple
from datetime import UTC, datetime

import httpx
import pytest

import probe_dataset
from probe_dataset import Resource, Target, freshness, parse_resource, select
from riskua.http.client import HttpClient
from riskua.http.gate import Timer

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
EDR_ID = "03cc1239-3988-4451-aa0d-aadb77448714"
GONE_ID = "00000000-0000-0000-0000-000000000000"
UO_URL = "https://data.gov.ua/dataset/x/resource/y/download/uo.zip"
SCHEMA_URL = "https://data.gov.ua/dataset/x/resource/z/download/uo_schema.zip"


def day(year: int, month: int, number: int) -> datetime:
    return datetime(year, month, number, tzinfo=UTC)


# --- Метадані


def test_parse_resource_reads_ckan_fields():
    raw = {
        "name": "UO.zip",
        "format": "ZIP",
        "size": 328319609,
        "last_modified": "2026-11-10T10:05:42.593602",
        "url": UO_URL,
        "file_hash_sum": "abc",
    }
    modified = datetime(2026, 11, 10, 10, 5, 42, 593602, tzinfo=UTC)
    assert parse_resource(raw) == Resource("UO.zip", "ZIP", 328319609, modified, UO_URL, "abc")


def test_parse_resource_tolerates_missing_fields():
    resource = parse_resource({"file_size": "12", "created": "not a date"})
    assert (resource.name, resource.size, resource.modified, resource.hash_sum) == (
        "",
        12,
        None,
        None,
    )


def test_select_prefers_exact_name_then_newest_match():
    old = Resource("UO.zip", "ZIP", 1, day(2025, 1, 1), "u/old", None)
    new = Resource("UO.zip", "ZIP", 1, day(2026, 1, 1), "u/new", None)
    schema = Resource("UO_schema.zip", "ZIP", 1, day(2026, 2, 1), "u/schema", None)
    assert select([old, schema, new], ("uo.zip",)) == [new]
    assert select([old, schema, new], ("schema",)) == [schema]
    assert select([old], ("missing",)) == []


@pytest.mark.parametrize(
    ("frequency", "newest", "verdict"),
    [
        ("once a day", day(2026, 12, 3), "заявлено «once a day» — свіжий"),
        ("once a day", day(2022, 2, 23), "заявлено «once a day» — **застарів**"),
        ("once a month", day(2026, 10, 1), "заявлено «once a month» — **застарів**"),
        ("once a year", day(2026, 1, 1), "заявлено «once a year» — свіжий"),
        (None, day(2026, 12, 3), "частота не вказана: «—»"),
    ],
)
def test_freshness_compares_age_with_declared_frequency(frequency, newest, verdict):
    assert verdict in freshness(frequency, newest, NOW)


def test_freshness_without_dates():
    assert freshness("once a day", None, NOW) == "дата зміни ресурсів невідома"


# --- Увесь звіт без мережі


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


SUBJECT = (
    '<SUBJECT><NAME>ТОВ "А"</NAME><EDRPOU>40075815</EDRPOU>'
    "<BOSS>Іваненко Петро Миколайович</BOSS><STAN>зареєстровано</STAN></SUBJECT>"
)
UO_XML = f'<?xml version="1.0" encoding="windows-1251"?><DATA>{SUBJECT * 5}</DATA>'.encode("cp1251")
SCHEMA = b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'


class FakeSites:
    """data.gov.ua і решта сайтів: метадані, два архіви, реєстр санкцій без ключа."""

    def __init__(self) -> None:
        self.files = {
            UO_URL: zip_bytes({"UO_FULL.xml": UO_XML}),
            SCHEMA_URL: zip_bytes({"UO.xsd": SCHEMA}),
        }
        self.requested: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requested.append(url)
        if url.startswith(probe_dataset.CKAN_PACKAGE):
            if request.url.params["id"] != EDR_ID:
                return httpx.Response(404, json={"success": False})
            return httpx.Response(200, json={"success": True, "result": self.package()})
        if url in self.files:
            return httpx.Response(200, content=self.files[url], headers={"ETag": '"v1"'})
        if "nsdc" in url:
            return httpx.Response(401)
        return httpx.Response(200, text="ok")

    def package(self) -> dict:
        def resource(name: str, url: str) -> dict:
            size = len(self.files[url])
            return {"name": name, "format": "ZIP", "size": size, "url": url,
                    "last_modified": "2026-11-30T09:00:00"}  # fmt: skip

        return {
            "title": "Єдиний державний реєстр",
            "organization": {"title": "Міністерство юстиції України"},
            "update_frequency": "once a week",
            "resources": [resource("UO.zip", UO_URL), resource("UO_schema.zip", SCHEMA_URL)],
        }


@pytest.fixture
def sites(monkeypatch) -> FakeSites:
    fake = FakeSites()

    async def no_sleep(seconds: float) -> None:
        return None

    def client(contact: str) -> HttpClient:
        timer = Timer(lambda: 0.0, no_sleep)
        return HttpClient(contact, transport=httpx.MockTransport(fake), timer=timer)

    targets = (
        Target("edr", "ЄДР: юридичні особи", EDR_ID, ("UO_schema.zip", "UO.zip")),
        Target("gone", "Набір, якого немає", GONE_ID),
    )
    monkeypatch.setattr(probe_dataset, "HttpClient", client)
    monkeypatch.setattr(probe_dataset, "setup_logging", lambda level: None)
    monkeypatch.setattr(probe_dataset, "TARGETS", targets)
    monkeypatch.setattr(probe_dataset.clock, "now", lambda: NOW)
    return fake


def test_report_describes_datasets_without_personal_data(sites, capsys, tmp_path):
    assert probe_dataset.main(["--workdir", str(tmp_path)]) == 0
    report = capsys.readouterr().out
    nsdc = "https://api-drs.nsdc.gov.ua/v2/subjects?subjectType=legal"
    assert f"| {nsdc} | недоступно: http_401 |" in report
    assert "## edr — ЄДР: юридичні особи" in report
    assert "(4 дн. тому), заявлено «once a week» — свіжий" in report
    assert 'ETag: "v1"' in report
    assert "#### UO.xsd" in report
    assert "<xs:schema" in report
    assert "#### UO_FULL.xml" in report
    assert "XML, кодування з прологу: windows-1251, корінь `DATA`, запис `SUBJECT`." in report
    assert "«зареєстровано» 5" in report
    assert "Записів: 5 (прочитано весь файл)." in report
    assert "Іваненко" not in report
    assert f"Набору {GONE_ID} на data.gov.ua немає (HTTP 404)." in report
    assert list(tmp_path.iterdir()) == []


def test_metadata_only_downloads_nothing(sites, capsys):
    assert probe_dataset.main(["--metadata-only", "edr"]) == 0
    report = capsys.readouterr().out
    assert "| UO.zip | ZIP |" in report
    assert "Обсяг: лише метадані й доступність сайтів." in report
    assert UO_URL not in sites.requested


def test_resource_is_skipped_when_disk_is_almost_full(sites, capsys, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(probe_dataset.shutil, "disk_usage", lambda path: usage(1, 1, 1024))
    probe_dataset.main(["edr"])
    report = capsys.readouterr().out
    assert "Пропущено: вільно 1,0 КБ" in report
    assert UO_URL not in sites.requested


def test_unknown_target_is_an_error(sites, capsys):
    with pytest.raises(SystemExit) as caught:
        probe_dataset.main(["nope"])
    assert caught.value.code == 2
    assert "невідомі набори: nope" in capsys.readouterr().err
