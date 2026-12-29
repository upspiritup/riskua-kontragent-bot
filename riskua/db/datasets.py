"""SQL завантаження наборів: журнал dataset_runs, проміжні таблиці, COPY і підміна робочих.

Набір пишеться через COPY у проміжні таблиці <таблиця>_load. Вони UNLOGGED: після збою їх
не треба відновлювати, а запис швидший. Робочі таблиці підміняються в одній транзакції
через DELETE та INSERT, а не перейменуванням: перевірки під час підміни читають старі дані
й не чекають на блокування таблиці. Таблиці набору, що накопичується, лише доповнюються.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

type Connection = psycopg.Connection[TupleRow]

STAGING_SUFFIX = "_load"

START_RUN = "INSERT INTO dataset_runs (dataset, status) VALUES (%s, 'running') RETURNING id"
FINISH_RUN = """
    UPDATE dataset_runs
    SET finished_at = now(), status = %s, row_count = %s, source_url = %s,
        source_modified_at = %s, source_hash = %s, error = %s
    WHERE id = %s
"""
LAST_LOADED = """
    SELECT source_hash, row_count FROM dataset_runs
    WHERE dataset = %s AND status = 'loaded'
    ORDER BY started_at DESC LIMIT 1
"""


@dataclass(frozen=True, slots=True)
class Table:
    """Робоча таблиця набору і колонки, які пише завантаження, у порядку значень рядка."""

    name: str
    columns: tuple[str, ...]

    @classmethod
    def of(cls, name: str, columns: str) -> Table:
        """Таблиця з переліку колонок через пробіл: довгий перелік не займає рядок на колонку."""
        return cls(name, tuple(columns.split()))

    @property
    def staging(self) -> str:
        return f"{self.name}{STAGING_SUFFIX}"


@dataclass(frozen=True, slots=True)
class RunResult:
    """Чим скінчилося завантаження: рядок журналу dataset_runs."""

    status: str
    row_count: int | None = None
    source_url: str | None = None
    source_modified_at: datetime | None = None
    source_hash: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class LoadedRun:
    """Останнє успішне завантаження: з якого файла і скільки рядків головної таблиці."""

    source_hash: str | None
    row_count: int


def connect(url: str) -> Connection:
    """З'єднання для завантаження: кожна команда — своя транзакція, якщо не сказано інакше."""
    return psycopg.connect(url, autocommit=True)


def start_run(conn: Connection, dataset: str) -> int:
    """Запис «running» у журналі; повертає його id."""
    return int(conn.execute(START_RUN, (dataset,)).fetchall()[0][0])


def finish_run(conn: Connection, run_id: int, result: RunResult) -> None:
    """Закриває запис журналу результатом."""
    values = (result.status, result.row_count, result.source_url, result.source_modified_at)
    conn.execute(FINISH_RUN, (*values, result.source_hash, result.error, run_id))


def last_loaded(conn: Connection, dataset: str) -> LoadedRun | None:
    """Останнє завантаження, після якого таблиці підмінили; None — такого ще не було."""
    rows = conn.execute(LAST_LOADED, (dataset,)).fetchall()
    return LoadedRun(rows[0][0], int(rows[0][1] or 0)) if rows else None


def create_staging(conn: Connection, tables: Sequence[Table]) -> None:
    """Порожні проміжні таблиці з тими самими колонками; залишки минулого збою видаляються."""
    drop_staging(conn, tables)
    for table in tables:
        conn.execute(
            sql.SQL("CREATE UNLOGGED TABLE {} (LIKE {} INCLUDING DEFAULTS)").format(
                sql.Identifier(table.staging), sql.Identifier(table.name)
            )
        )


def drop_staging(conn: Connection, tables: Sequence[Table]) -> None:
    """Видаляє проміжні таблиці, якщо вони є."""
    for table in tables:
        conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(table.staging)))


class StagingWriter:
    """Рядки в проміжні таблиці: на кожну таблицю — своє з'єднання і свій COPY.

    Один прохід файла дає рядки кількох таблиць упереміш, а одне з'єднання за раз веде лише
    один COPY. counts — скільки рядків записано в кожну таблицю.
    """

    def __init__(self, copies: Mapping[str, psycopg.Copy]) -> None:
        self._copies = copies
        self.counts = dict.fromkeys(copies, 0)

    def write(self, table: str, values: Sequence[object]) -> None:
        self._copies[table].write_row(values)
        self.counts[table] += 1


@contextmanager
def copy_into_staging(url: str, tables: Sequence[Table]) -> Iterator[StagingWriter]:
    """Відкриває COPY у кожну проміжну таблицю; виняток усередині скасовує всі COPY."""
    with ExitStack() as stack:
        copies = {}
        for table in tables:
            conn = stack.enter_context(connect(url))
            cursor = stack.enter_context(conn.cursor())
            statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier(table.staging),
                sql.SQL(", ").join(map(sql.Identifier, table.columns)),
            )
            copies[table.name] = stack.enter_context(cursor.copy(statement))
        yield StagingWriter(copies)


def replace_tables(conn: Connection, tables: Sequence[Table], *, accumulate: bool = False) -> None:
    """В одній транзакції замінює вміст робочих таблиць проміжними, потім оновлює статистику.

    accumulate — таблиці набору, що накопичується: старі рядки лишаються, а рядок, який уже є
    за унікальним індексом таблиці, вдруге не додається.
    """
    keep = sql.SQL(" ON CONFLICT DO NOTHING" if accumulate else "")
    with conn.transaction():
        for table in tables:
            columns = sql.SQL(", ").join(map(sql.Identifier, table.columns))
            target = sql.Identifier(table.name)
            if not accumulate:
                conn.execute(sql.SQL("DELETE FROM {}").format(target))
            conn.execute(
                sql.SQL("INSERT INTO {} ({}) SELECT {} FROM {}{}").format(
                    target, columns, columns, sql.Identifier(table.staging), keep
                )
            )
        drop_staging(conn, tables)
    for table in tables:
        # Без свіжої статистики планувальник може не взяти індекс за edrpou.
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table.name)))
