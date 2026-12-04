"""Підробні годинник і сервер для тестів riskua/http: без мережі й без справжніх пауз."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from riskua.http.client import HttpClient
from riskua.http.gate import Timer

CONTACT = "mailto:test@example.com"

# Відповідь сервера: готова відповідь, фабрика відповіді (для потокових тіл) або виняток httpx.
type Reply = httpx.Response | Callable[[], httpx.Response] | Exception


class FakeClock:
    """Монотонний годинник, який іде вперед лише на час «сну»; паузи запам'ятовуються."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 3))
        self.now += seconds

    @property
    def timer(self) -> Timer:
        return Timer(self.monotonic, self.sleep)


class Server:
    """Підробний сервер: відповідає по черзі, останню відповідь повторює; запити запам'ятовує."""

    def __init__(self, replies: tuple[Reply, ...]) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            # Свіжа копія: httpx позначає прочитану відповідь, і вдруге її не віддати.
            return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)
        return reply()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def serve(clock: FakeClock) -> Callable[..., tuple[HttpClient, Server]]:
    """serve(відповідь, ...) -> (клієнт, сервер). Випадкова добавка до пауз — jitter (0–1)."""

    def make(*replies: Reply, jitter: float = 0.0) -> tuple[HttpClient, Server]:
        server = Server(replies)
        transport = httpx.MockTransport(server)
        client = HttpClient(CONTACT, transport=transport, timer=clock.timer, jitter=lambda: jitter)
        return client, server

    return make
