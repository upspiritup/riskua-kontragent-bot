"""Тести riskua/bot/notify.py: текст сповіщення адміну і надсилання без справжнього Telegram."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import SendMessage

from riskua.bot import notify

TOKEN = "123456:TEST-token_value"
ADMIN = -100123


class RecordingSession(BaseSession):
    """Сесія, яка нікуди не ходить, а запам'ятовує запити бота; fail — імітує збій мережі."""

    def __init__(self, fail: bool = False) -> None:
        super().__init__()
        self.requests: list[Any] = []
        self.fail = fail

    async def close(self) -> None:
        return None

    async def make_request(self, bot: Bot, method: Any, *args: Any, **kwargs: Any) -> Any:
        if self.fail:
            raise ConnectionError("telegram unreachable")
        self.requests.append(method)

    async def stream_content(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


@pytest.fixture
def settings(monkeypatch, tmp_path):
    """Оточення без .env: токен і chat id адміна задано змінними."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKUA_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("RISKUA_ADMIN_CHAT_ID", str(ADMIN))
    monkeypatch.setattr(notify, "setup_logging", lambda level: None)


@pytest.mark.parametrize(
    ("dataset", "code", "expected"),
    [
        ("edr", 1, "«ЄДР»: збій"),
        ("debtors", 2, "«реєстр боржників»: рядків поменшало понад 10 %"),
        ("amcu", 75, "«АМКУ»: попередній запуск ще триває"),
        ("bankruptcy", 1, "«справи про банкрутство»: збій"),
        ("edr", 137, "забракло пам'яті"),
        ("edr", 125, "помилка запуску (Docker)"),
        ("new_set", 1, "«new_set»: збій"),
    ],
)
def test_alert_names_dataset_and_problem(dataset, code, expected):
    text = notify.ingest_alert(dataset, code)
    assert expected in text
    assert f"Код виходу {code}" in text


def test_main_sends_alert_to_admin(settings):
    session = RecordingSession()
    assert notify.main(["edr", "2"], session=session) == 0
    [request] = session.requests
    assert isinstance(request, SendMessage)
    assert request.chat_id == ADMIN
    assert request.text == notify.ingest_alert("edr", 2)
    assert TOKEN not in request.text


def test_main_without_admin_chat_id_fails_softly(settings, monkeypatch, caplog):
    monkeypatch.delenv("RISKUA_ADMIN_CHAT_ID")
    session = RecordingSession()
    with caplog.at_level(logging.ERROR, logger="riskua.bot.notify"):
        assert notify.main(["edr", "1"], session=session) == 1
    assert session.requests == []
    assert "RISKUA_ADMIN_CHAT_ID" in caplog.text


def test_main_network_failure_returns_one(settings, caplog):
    with caplog.at_level(logging.ERROR, logger="riskua.bot.notify"):
        assert notify.main(["amcu", "1"], session=RecordingSession(fail=True)) == 1
    [record] = caplog.records
    assert (record.getMessage(), record.dataset, record.code) == ("admin_notify_failed", "amcu", 1)
