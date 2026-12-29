"""Єдиний HTTP-клієнт проєкту (правила, розділ 5): User-Agent, ліміти, повтори, запобіжник.

Відповідь — знахідка (2xx, 304) чи «немає» (404, 410), обидві як Response, або
SourceUnavailableError: збій, відмова, перевантаження. Недоступність не підвищує ризик
(архітектура, правило 6), а відмова сайту — не привід пробувати інакше: обходу захисту немає.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Self

import httpx

from riskua import __version__, clock
from riskua.http.gate import HostGate, Timer
from riskua.http.limits import (
    CONNECT_TIMEOUT,
    DOWNLOAD_CHUNK_BYTES,
    DOWNLOAD_READ_TIMEOUT,
    LIVE_MAX_BYTES,
    LIVE_READ_TIMEOUT,
    RETRY_AFTER_LIMIT,
    RETRY_DELAYS,
    RETRY_JITTER,
    limit_for,
)

log = logging.getLogger(__name__)

TOO_MANY_REQUESTS = 429
NOT_MODIFIED = 304
# Відповіді по суті, крім 2xx: файл не змінився; сторінки чи запису немає.
NOT_FOUND_STATUSES = frozenset({404, 410})
ANSWER_STATUSES = NOT_FOUND_STATUSES | {NOT_MODIFIED}
LIVE_TIMEOUT = httpx.Timeout(LIVE_READ_TIMEOUT, connect=CONNECT_TIMEOUT)


class SourceUnavailableError(Exception):
    """Джерело зараз не дало відповіді по суті. reason — код для журналу і /status."""

    def __init__(self, host: str, reason: str) -> None:
        super().__init__(f"{host}: {reason}")
        self.host = host
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Response:
    """Прочитана жива відповідь."""

    url: str
    status: int
    headers: Mapping[str, str]
    content: bytes

    @property
    def found(self) -> bool:
        """Сторінка чи запис є: не 404 і не 410."""
        return self.status not in NOT_FOUND_STATUSES

    def json(self) -> Any:
        """Тіло як JSON; нерозбірне тіло — ValueError."""
        return json.loads(self.content)


@dataclass(frozen=True, slots=True)
class Download:
    """Результат завантаження набору. Для 304 файла немає: у джерелі він не змінився.

    У headers — ETag і Last-Modified: за ними наступне завантаження питає, чи змінився файл.
    """

    url: str
    status: int
    path: Path | None
    size: int
    headers: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class _Failure:
    """Невдала спроба: код причини, чи можна повторити і скільки просив чекати сервер."""

    reason: str
    retryable: bool = True
    retry_after: float | None = None


type Reader[T] = Callable[[httpx.Response], Awaitable[T]]


def user_agent(contact: str) -> str:
    """Чесний User-Agent: назва бота, версія і як зв'язатися з власником."""
    return f"RiskUA-Bot/{__version__} (+{contact})"


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """Скільки чекати за заголовком Retry-After: число секунд або HTTP-дата; інше — None."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return None if moment.tzinfo is None else max(0.0, (moment - now).total_seconds())


class HttpClient:
    """HTTP-клієнт процесу. Закривається через `async with` або aclose()."""

    def __init__(
        self,
        contact: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timer: Timer | None = None,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent(contact)},
            timeout=LIVE_TIMEOUT,
            follow_redirects=True,
            transport=transport,
        )
        self._timer = timer or Timer(time.monotonic, asyncio.sleep)
        self._jitter = jitter
        self._gates: dict[str, HostGate] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Закриває з'єднання."""
        await self._client.aclose()

    async def get(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Response:
        """GET живого джерела: знахідка чи 404/410, інакше SourceUnavailableError."""
        request = self._client.build_request("GET", url, params=params, headers=headers)
        return await self._send(request, _read_live)

    async def download(
        self,
        url: str,
        destination: Path,
        *,
        headers: Mapping[str, str] | None = None,
        read_timeout: float = DOWNLOAD_READ_TIMEOUT,
    ) -> Download:
        """Потоково зберігає файл набору в destination.

        If-None-Match чи If-Modified-Since у headers дають 304, якщо файл не змінився.
        Файл пишеться поруч із суфіксом .part і перейменовується лише після повного
        завантаження: обірване завантаження не лишає напівфайла під справжнім ім'ям.
        read_timeout — найдовша пауза між порціями даних; повільному джерелу —
        SLOW_DOWNLOAD_READ_TIMEOUT.
        """
        timeout = httpx.Timeout(read_timeout, connect=CONNECT_TIMEOUT)
        request = self._client.build_request("GET", url, headers=headers, timeout=timeout)
        return await self._send(request, lambda response: _save(response, destination))

    async def _send[T](self, request: httpx.Request, read: Reader[T]) -> T:
        """Спроби з паузами між ними; запобіжник перевіряється перед кожною."""
        host = request.url.host
        gate = self._gate(host)
        attempt = 0
        while True:
            if gate.is_open:
                raise SourceUnavailableError(host, "breaker_open")
            outcome = await self._attempt(request, read, gate)
            if not isinstance(outcome, _Failure):
                gate.record_success()
                return outcome
            gate.record_failure()
            wait = None if gate.is_open else self._pause(outcome, attempt)
            if wait is None:
                log.warning("http_unavailable", extra={"host": host, "reason": outcome.reason})
                raise SourceUnavailableError(host, outcome.reason)
            extra = {"host": host, "reason": outcome.reason, "attempt": attempt + 1}
            log.info("http_retry", extra={**extra, "wait": round(wait, 2)})
            await self._timer.sleep(wait)
            attempt += 1

    async def _attempt[T](
        self, request: httpx.Request, read: Reader[T], gate: HostGate
    ) -> T | _Failure:
        """Одна спроба: місце в черзі хоста, запит, статус, читання тіла."""
        try:
            async with gate.slot():
                response = await self._client.send(request, stream=True)
                try:
                    return await _classify(response, read)
                finally:
                    await response.aclose()
        except httpx.TimeoutException:
            return _Failure("timeout")
        except httpx.TransportError:
            # З'єднання не встановилося, обірвалося посеред тіла або сервер порушив протокол.
            return _Failure("network_error")
        except httpx.RequestError:
            # Забагато переадресацій чи нерозбірне стиснення: повтор нічого не змінить.
            return _Failure("request_error", retryable=False)

    def _pause(self, failure: _Failure, attempt: int) -> float | None:
        """Пауза перед наступною спробою; None — повторювати не можна."""
        if not failure.retryable or attempt >= len(RETRY_DELAYS):
            return None
        backoff = RETRY_DELAYS[attempt] + self._jitter() * RETRY_JITTER
        return backoff if failure.retry_after is None else max(backoff, failure.retry_after)

    def _gate(self, host: str) -> HostGate:
        gate = self._gates.get(host)
        if gate is None:
            gate = self._gates[host] = HostGate(limit_for(host), self._timer)
        return gate


async def _classify[T](response: httpx.Response, read: Reader[T]) -> T | _Failure:
    """Статус відповіді -> читання тіла, повтор або відмова."""
    status = response.status_code
    if response.is_success or status in ANSWER_STATUSES:
        return await read(response)
    reason = f"http_{status}"
    if status != TOO_MANY_REQUESTS and not response.is_server_error:
        return _Failure(reason, retryable=False)
    wait = retry_after_seconds(response.headers.get("Retry-After"), clock.now())
    if wait is not None and wait > RETRY_AFTER_LIMIT:
        return _Failure("retry_after_too_long", retryable=False)
    return _Failure(reason, retry_after=wait)


async def _read_live(response: httpx.Response) -> Response:
    """Тіло живої відповіді в пам'ять, не більше LIVE_MAX_BYTES."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > LIVE_MAX_BYTES:
            raise SourceUnavailableError(response.url.host, "too_large")
    return Response(str(response.url), response.status_code, response.headers, bytes(body))


async def _save(response: httpx.Response, destination: Path) -> Download:
    """Тіло відповіді у файл; 304 — файл у джерелі не змінився, писати нічого."""
    status = response.status_code
    if status == NOT_MODIFIED:
        path, size = None, 0
    elif status == httpx.codes.OK:
        path, size = destination, await _write_file(response, destination)
    else:
        raise SourceUnavailableError(response.url.host, f"http_{status}")
    return Download(str(response.url), status, path, size, response.headers)


async def _write_file(response: httpx.Response, destination: Path) -> int:
    """Порції тіла в destination.part, після останньої — перейменування в destination."""
    partial = destination.with_name(f"{destination.name}.part")
    size = 0
    try:
        with partial.open("wb") as file:
            async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_BYTES):
                file.write(chunk)
                size += len(chunk)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(destination)
    return size
