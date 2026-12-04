"""Черга до одного хоста: скільки запитів одночасно, як часто, і запобіжник."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from riskua.http.limits import BREAKER_COOLDOWN, BREAKER_FAILURES, HostLimit


@dataclass(frozen=True, slots=True)
class Timer:
    """Монотонний годинник і сон. У тестах — підробні, щоб не чекати справжніми секундами."""

    monotonic: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]


class HostGate:
    """Ліміти одного хоста на весь процес.

    Одночасність тримає семафор, частоту — проміжок між стартами запитів. Запобіжник рахує
    невдалі спроби поспіль: після BREAKER_FAILURES хост вимикається на BREAKER_COOLDOWN
    секунд. Перша ж невдача після паузи вимикає його знову, перша вдача — скидає лічильник.
    """

    def __init__(self, limit: HostLimit, timer: Timer) -> None:
        self._semaphore = asyncio.Semaphore(limit.concurrent)
        self._interval = 1.0 / limit.per_second
        self._timer = timer
        self._next_start: float | None = None
        self._failures = 0
        self._open_until: float | None = None

    @property
    def is_open(self) -> bool:
        """Запобіжник спрацював: запити до хоста зараз не надсилаються."""
        return self._open_until is not None and self._timer.monotonic() < self._open_until

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Місце для одного запиту: вільний слот і пауза після попереднього старту."""
        async with self._semaphore:
            now = self._timer.monotonic()
            start = now if self._next_start is None else max(now, self._next_start)
            # Час старту займається до сну: наступний запит стане в чергу після цього.
            self._next_start = start + self._interval
            if start > now:
                await self._timer.sleep(start - now)
            yield

    def record_success(self) -> None:
        """Хост відповів по суті: лічильник помилок поспіль починається знову."""
        self._failures = 0

    def record_failure(self) -> None:
        """Невдала спроба: збій, перевантаження або відмова."""
        self._failures += 1
        if self._failures >= BREAKER_FAILURES:
            self._open_until = self._timer.monotonic() + BREAKER_COOLDOWN
