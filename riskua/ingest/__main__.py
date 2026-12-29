"""Завантаження набору в базу; запускає cron на сервері.

    python -m riskua.ingest run edr|debtors|amcu|bankruptcy|finstat|nazk [--workdir ПАПКА]
    python -m riskua.ingest run finstat --file АРХІВ   # збережена копія замість data.gov.ua

Файли АМКУ кладе власник у папку RISKUA_INBOX_DIR/amcu (сервер не може завантажити їх сам).
Реєстру НАЗК потрібен ключ відбитка ПІБ RISKUA_PERSON_KEY.
Код виходу: 0 — завантажено або файл не змінився; 1 — збій; 2 — рядків замало, таблиці
не підмінено (потрібна увага людини).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from riskua.config import Settings, load_settings
from riskua.db.datasets import RunResult
from riskua.http.client import HttpClient
from riskua.ingest.amcu import AMCU
from riskua.ingest.bankruptcy import BANKRUPTCY
from riskua.ingest.base import Context, Dataset, run
from riskua.ingest.debtors import DEBTORS
from riskua.ingest.edr import EDR
from riskua.ingest.finstat import FINSTAT
from riskua.ingest.nazk import nazk_dataset
from riskua.logs import setup_logging

DATASETS = {dataset.key: dataset for dataset in (EDR, DEBTORS, AMCU, BANKRUPTCY, FINSTAT)}
# Набори, яким потрібен ключ відбитка ПІБ: збираються, коли налаштування вже прочитано.
KEYED_DATASETS = {"nazk": nazk_dataset}
EXIT_CODES = {"loaded": 0, "unchanged": 0, "rejected": 2}
# Стала назва: під python -m модуль називається __main__, а в журналі потрібна справжня.
log = logging.getLogger("riskua.ingest")


async def _run(
    dataset: Dataset, settings: Settings, workdir: Path, source_file: Path | None
) -> RunResult:
    # Папка власника потрібна лише наборам, яких сервер не завантажує сам.
    needs_inbox = dataset.inbox is not None and source_file is None
    inbox = settings.require_inbox_dir() if needs_inbox else None
    async with HttpClient(settings.contact) as http:
        context = Context(settings.require_database_url(), workdir, http, inbox, source_file)
        return await run(dataset, context)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Завантаження набору даних у базу RiskUA.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="завантажити набір, якщо файл змінився")
    run_parser.add_argument("dataset", choices=sorted([*DATASETS, *KEYED_DATASETS]))
    run_parser.add_argument(
        "--workdir",
        type=Path,
        default=Path(tempfile.gettempdir()) / "riskua-ingest",
        help="куди завантажувати файл (типово — тимчасова папка системи)",
    )
    run_parser.add_argument(
        "--file",
        type=Path,
        help="файл набору на диску замість data.gov.ua: копія, якої в джерелі вже немає",
    )
    args = parser.parse_args(argv)
    settings = load_settings()
    setup_logging(settings.log_level)
    try:
        if args.dataset in KEYED_DATASETS:
            dataset = KEYED_DATASETS[args.dataset](settings.require_person_key())
        else:
            dataset = DATASETS[args.dataset]
        result = asyncio.run(_run(dataset, settings, args.workdir, args.file))
    except Exception:
        log.exception("ingest_failed", extra={"dataset": args.dataset})
        return 1
    return EXIT_CODES.get(result.status, 1)


if __name__ == "__main__":
    sys.exit(main())
