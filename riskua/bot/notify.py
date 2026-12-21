"""Сповіщення адміну в Telegram: python -m riskua.bot.notify <набір> <код виходу>.

Запускає deploy/ingest-cron.sh, коли завантаження набору за розкладом завершилося не з
кодом 0. Токен бота й chat id адміна — з .env (RISKUA_BOT_TOKEN, RISKUA_ADMIN_CHAT_ID). У
тексті лише назва набору і що сталося: ні токенів, ні шляхів, ні тексту помилки.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence

from aiogram import Bot
from aiogram.client.session.base import BaseSession

from riskua.bot import texts
from riskua.config import load_settings
from riskua.logs import setup_logging

# Стала назва: під python -m модуль називається __main__, а в журналі потрібна справжня.
log = logging.getLogger("riskua.bot.notify")


def ingest_alert(dataset: str, code: int) -> str:
    """Текст сповіщення: який набір і що сталося."""
    name = texts.DATASET_NAMES.get(dataset, dataset)
    problem = texts.INGEST_PROBLEMS.get(code, texts.INGEST_OTHER_PROBLEM)
    return texts.INGEST_ALERT.format(dataset=name, problem=problem, code=code)


async def send(token: str, chat_id: int, text: str, session: BaseSession | None = None) -> None:
    """Одне повідомлення від імені бота; сесія закривається, щоб процес завершився чисто."""
    bot = Bot(token, session=session)
    try:
        await bot.send_message(chat_id, text)
    finally:
        await bot.session.close()


def main(argv: Sequence[str] | None = None, session: BaseSession | None = None) -> int:
    """Код виходу 0 — надіслано; 1 — не вдалося (причина — у журналі обгортки)."""
    parser = argparse.ArgumentParser(description="Сповіщення адміну про завантаження набору.")
    parser.add_argument("dataset", help="набір: edr, debtors, amcu")
    parser.add_argument("code", type=int, help="код виходу завантаження")
    args = parser.parse_args(argv)
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        token, chat_id = settings.require_bot_token(), settings.require_admin_chat_id()
        asyncio.run(send(token, chat_id, ingest_alert(args.dataset, args.code), session))
    except Exception:
        log.exception("admin_notify_failed", extra={"dataset": args.dataset, "code": args.code})
        return 1
    log.info("admin_notified", extra={"dataset": args.dataset, "code": args.code})
    return 0


if __name__ == "__main__":
    sys.exit(main())
