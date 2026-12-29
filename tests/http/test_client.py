"""Тести riskua/http/client.py: відповіді, повтори на 429 і 5xx, Retry-After, таймаути,
запобіжник, ліміти на хост і потокове завантаження файлів."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest

from riskua import __version__
from riskua.http import client as client_module
from riskua.http.client import HttpClient, SourceUnavailableError, retry_after_seconds

URL = "https://data.example.gov.ua/api/item"
PROZORRO = "https://public.api.openprocurement.org/api/2.5/tenders/1"


def ok(text: str = "ok", **kwargs) -> httpx.Response:
    return httpx.Response(200, text=text, **kwargs)


def status(code: int, **headers: str) -> httpx.Response:
    return httpx.Response(code, headers=headers)


def get(client: HttpClient, url: str = URL) -> client_module.Response:
    return asyncio.run(client.get(url))


# --- Відповіді по суті


def test_every_request_has_honest_user_agent(serve):
    client, server = serve(ok())
    get(client)
    expected = f"RiskUA-Bot/{__version__} (+mailto:test@example.com)"
    assert server.requests[0].headers["User-Agent"] == expected


def test_found_page_is_returned_with_body(serve, clock):
    client, server = serve(ok('{"name": "test"}'))
    response = asyncio.run(client.get(URL, params={"code": "00032129"}))
    assert response.status == 200
    assert response.found
    assert response.json() == {"name": "test"}
    assert server.requests[0].url.params["code"] == "00032129"
    assert server.requests[0].extensions["timeout"]["read"] == 15.0
    assert server.requests[0].extensions["timeout"]["connect"] == 5.0
    assert clock.sleeps == []


@pytest.mark.parametrize("code", [404, 410])
def test_not_found_is_an_answer_without_retries(serve, clock, code):
    client, server = serve(status(code), ok())
    response = get(client)
    assert response.status == code
    assert not response.found
    assert len(server.requests) == 1
    assert clock.sleeps == []


# --- 429 і 5xx: повтори з паузами


def test_429_is_retried_with_growing_pauses(serve, clock):
    client, server = serve(status(429), status(429), status(429), ok())
    assert get(client).status == 200
    assert len(server.requests) == 4
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_429_after_three_retries_means_unavailable(serve, clock):
    client, server = serve(status(429))
    with pytest.raises(SourceUnavailableError, match="http_429") as caught:
        get(client)
    assert caught.value.host == "data.example.gov.ua"
    assert caught.value.reason == "http_429"
    assert len(server.requests) == 4
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_pauses_get_random_addition_up_to_half_a_second(serve, clock):
    client, _ = serve(status(503), status(503), ok(), jitter=1.0)
    get(client)
    assert clock.sleeps == [1.5, 2.5]


@pytest.mark.parametrize("code", [500, 502, 503, 504])
def test_server_error_is_retried(serve, clock, code):
    client, server = serve(status(code), ok())
    assert get(client).status == 200
    assert len(server.requests) == 2
    assert clock.sleeps == [1.0]


@pytest.mark.parametrize("code", [400, 401, 403, 451])
def test_refusal_is_not_retried(serve, clock, code):
    client, server = serve(status(code), ok())
    with pytest.raises(SourceUnavailableError, match=f"http_{code}"):
        get(client)
    assert len(server.requests) == 1
    assert clock.sleeps == []


# --- Retry-After


def test_retry_after_is_honoured(serve, clock):
    client, _ = serve(status(429, **{"Retry-After": "7"}), ok())
    assert get(client).status == 200
    assert clock.sleeps == [7.0]


def test_short_retry_after_does_not_shorten_the_pause(serve, clock):
    client, _ = serve(status(503, **{"Retry-After": "0"}), ok())
    get(client)
    assert clock.sleeps == [1.0]


def test_retry_after_up_to_a_minute_is_waited(serve, clock):
    client, _ = serve(status(429, **{"Retry-After": "60"}), ok())
    get(client)
    assert clock.sleeps == [60.0]


def test_long_retry_after_means_unavailable_at_once(serve, clock):
    client, server = serve(status(429, **{"Retry-After": "120"}), ok())
    with pytest.raises(SourceUnavailableError, match="retry_after_too_long"):
        get(client)
    assert len(server.requests) == 1
    assert clock.sleeps == []


def test_retry_after_reads_seconds_and_http_dates():
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    assert retry_after_seconds("30", now) == 30.0
    assert retry_after_seconds(" 30 ", now) == 30.0
    assert retry_after_seconds("Thu, 03 Dec 2026 12:00:45 GMT", now) == 45.0
    assert retry_after_seconds("Thu, 03 Dec 2026 11:00:00 GMT", now) == 0.0


@pytest.mark.parametrize("value", [None, "", "soon", "-5", "Thu, 03 Dec 2026 12:00:45 -0000"])
def test_unreadable_retry_after_is_ignored(value):
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    assert retry_after_seconds(value, now) is None


# --- Таймаути й мережеві помилки


def test_timeout_is_retried(serve, clock):
    client, server = serve(httpx.ReadTimeout("slow"), ok())
    assert get(client).status == 200
    assert len(server.requests) == 2
    assert clock.sleeps == [1.0]


def test_timeouts_mean_unavailable_after_three_retries(serve, clock):
    client, server = serve(httpx.ConnectTimeout("no answer"))
    with pytest.raises(SourceUnavailableError, match="timeout"):
        get(client)
    assert len(server.requests) == 4
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_network_error_is_retried(serve, clock):
    client, _ = serve(httpx.ConnectError("refused"), httpx.RemoteProtocolError("closed"), ok())
    assert get(client).status == 200
    assert clock.sleeps == [1.0, 2.0]


def test_redirect_loop_is_not_retried(serve, clock):
    client, server = serve(httpx.TooManyRedirects("loop"))
    with pytest.raises(SourceUnavailableError, match="request_error"):
        get(client)
    assert len(server.requests) == 1


def test_oversized_live_response_is_not_read_to_the_end(serve, monkeypatch):
    monkeypatch.setattr(client_module, "LIVE_MAX_BYTES", 10)
    client, _ = serve(ok("x" * 11))
    with pytest.raises(SourceUnavailableError, match="too_large"):
        get(client)


# --- Запобіжник


def test_breaker_opens_after_five_failures_in_a_row(serve, clock):
    client, server = serve(status(500))

    async def scenario() -> int:
        with pytest.raises(SourceUnavailableError, match="http_500"):
            await client.get(URL)  # чотири спроби
        with pytest.raises(SourceUnavailableError, match="http_500"):
            await client.get(URL)  # п'ята помилка поспіль: без паузи і без повторів
        with pytest.raises(SourceUnavailableError, match="breaker_open"):
            await client.get(URL)  # запит не надсилається
        return len(server.requests)

    assert asyncio.run(scenario()) == 5
    assert clock.sleeps == [1.0, 2.0, 4.0, 1.0]


def test_breaker_closes_after_ten_minutes(serve, clock):
    client, server = serve(status(500))

    async def scenario() -> list[int]:
        for _ in range(2):
            with pytest.raises(SourceUnavailableError):
                await client.get(URL)
        clock.now += 599
        with pytest.raises(SourceUnavailableError, match="breaker_open"):
            await client.get(URL)
        clock.now += 1
        server.replies = [ok()]
        return [(await client.get(URL)).status, len(server.requests)]

    assert asyncio.run(scenario()) == [200, 6]


def test_success_resets_failures_in_a_row(serve):
    client, server = serve(
        status(500), status(500), status(500), ok(), status(500), status(500), ok()
    )

    async def scenario() -> list[int]:
        return [(await client.get(URL)).status, (await client.get(URL)).status]

    assert asyncio.run(scenario()) == [200, 200]
    assert len(server.requests) == 7


def test_breaker_is_per_host(serve):
    client, _ = serve(status(500), status(500), status(500), status(500), status(500), ok())

    async def scenario() -> int:
        for _ in range(2):
            with pytest.raises(SourceUnavailableError):
                await client.get(URL)
        return (await client.get(PROZORRO)).status

    assert asyncio.run(scenario()) == 200


# --- Ліміти на хост


def test_requests_to_unknown_host_start_once_a_second(serve, clock):
    client, _ = serve(ok())

    async def scenario() -> None:
        for _ in range(3):
            await client.get(URL)

    asyncio.run(scenario())
    assert clock.sleeps == [1.0, 1.0]


def test_prozorro_takes_three_requests_a_second(serve, clock):
    client, _ = serve(ok())

    async def scenario() -> None:
        for _ in range(3):
            await client.get(PROZORRO)

    asyncio.run(scenario())
    assert clock.sleeps == [0.333, 0.333]


def test_concurrent_requests_are_limited_per_host(clock):
    in_flight: Counter[str] = Counter()
    peaks: Counter[str] = Counter()

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        in_flight[host] += 1
        peaks[host] = max(peaks[host], in_flight[host])
        for _ in range(5):
            await asyncio.sleep(0)
        in_flight[host] -= 1
        return ok()

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        async with HttpClient("x", transport=transport, timer=clock.timer) as client:
            urls = [URL] * 3 + [PROZORRO] * 4
            await asyncio.gather(*(client.get(url) for url in urls))

    asyncio.run(scenario())
    assert peaks == {"data.example.gov.ua": 1, "public.api.openprocurement.org": 2}


# --- Завантаження файлів


def test_download_streams_body_to_file(serve, tmp_path, monkeypatch):
    monkeypatch.setattr(client_module, "DOWNLOAD_CHUNK_BYTES", 1024)
    body = bytes(range(256)) * 40
    headers = {"ETag": '"v1"', "Last-Modified": "Wed, 02 Dec 2026 10:00:00 GMT"}
    client, server = serve(httpx.Response(200, content=body, headers=headers))
    target = tmp_path / "edr.zip"
    result = asyncio.run(client.download(URL, target))
    assert target.read_bytes() == body
    assert sorted(path.name for path in tmp_path.iterdir()) == ["edr.zip"]
    assert (result.status, result.path, result.size) == (200, target, len(body))
    assert result.headers["ETag"] == '"v1"'
    assert server.requests[0].extensions["timeout"]["read"] == 60.0


def test_slow_source_gets_its_own_read_timeout(serve, tmp_path):
    client, server = serve(httpx.Response(200, content=b"[]"))
    asyncio.run(client.download(URL, tmp_path / "nazk.json", read_timeout=600.0))
    assert server.requests[0].extensions["timeout"]["read"] == 600.0
    assert server.requests[0].extensions["timeout"]["connect"] == 5.0


def test_download_of_unchanged_file_writes_nothing(serve, tmp_path):
    client, server = serve(status(304))
    result = asyncio.run(
        client.download(URL, tmp_path / "edr.zip", headers={"If-None-Match": '"v1"'})
    )
    assert (result.status, result.path, result.size) == (304, None, 0)
    assert list(tmp_path.iterdir()) == []
    assert server.requests[0].headers["If-None-Match"] == '"v1"'


class BrokenStream(httpx.AsyncByteStream):
    """Тіло, яке обривається після першої порції."""

    async def __aiter__(self):
        yield b"partial"
        raise httpx.ReadError("connection reset")


def test_broken_download_starts_again(serve, tmp_path, clock):
    client, _ = serve(lambda: httpx.Response(200, stream=BrokenStream()), ok("complete"))
    target = tmp_path / "edr.zip"
    asyncio.run(client.download(URL, target))
    assert target.read_bytes() == b"complete"
    assert clock.sleeps == [1.0]


def test_failed_download_leaves_no_partial_file(serve, tmp_path):
    client, server = serve(lambda: httpx.Response(200, stream=BrokenStream()))
    with pytest.raises(SourceUnavailableError, match="network_error"):
        asyncio.run(client.download(URL, tmp_path / "edr.zip"))
    assert len(server.requests) == 4
    assert list(tmp_path.iterdir()) == []


def test_missing_file_is_unavailable_without_retries(serve, tmp_path):
    client, server = serve(status(404))
    with pytest.raises(SourceUnavailableError, match="http_404"):
        asyncio.run(client.download(URL, tmp_path / "edr.zip"))
    assert len(server.requests) == 1
    assert list(tmp_path.iterdir()) == []
