"""Суди і банкрутство: оголошення ДСА у справах про банкрутство -> факти групи courts.

Справа — оголошення з одним номером справи (docs/sources/bankruptcy.md). Стадію дає найновіше
оголошення, що її називає; аукціони й збори кредиторів стадії не змінюють. Оголошень про закриття
справи в наборі немає, тож це остання відома стадія, а не обов'язково поточна. Судових справ ще
немає: за ними група має стан «не підключено» (docs/dossier.md, Д10).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import date

from riskua.db.lookup import BankruptcyRow
from riskua.domain.models import (
    BankruptcyCase,
    BankruptcyStage,
    CheckState,
    Coverage,
    Fact,
    FactKind,
    Group,
    Source,
)
from riskua.facts.sanctions import NOT_CONNECTED
from riskua.facts.text import names_differ

COURT_CASES_COVERAGE = Coverage(
    Group.COURTS, Source.COURT_CASES, CheckState.NOT_CONNECTED, reason=NOT_CONNECTED
)

# Види оголошень, що називають стадію, — тексти з файла, малими літерами. Оголошення щодо
# фізосіб (неплатоспроможність, погашення боргів) у базу не потрапляють (ingest/bankruptcy.py).
STAGES = {
    "повідомлення про відкриття процедури превентивної реструктуризації": (
        BankruptcyStage.PREVENTIVE
    ),
    "повідомлення про затвердження плану превентивної реструктуризації": (
        BankruptcyStage.PREVENTIVE
    ),
    "повідомлення про відкриття провадження у справі про банкрутство": BankruptcyStage.OPENED,
    "повідомлення про прийняття до розгляду заяви про затвердження плану санації до відкриття "
    "провадження у справі про банкрутство": BankruptcyStage.SANATION,
    "повідомлення про введення процедури санації": BankruptcyStage.SANATION,
    "повідомлення про визнання боржника банкрутом і відкриття ліквідаційної процедури": (
        BankruptcyStage.LIQUIDATION
    ),
}
# Оголошення, скасування й результати аукціонів з продажу майна.
AUCTION = "аукціон"
# Два оголошення про стадії в один день: береться пізніша за порядком процедури.
STAGE_ORDER = {stage: order for order, stage in enumerate(BankruptcyStage)}


def stage_of(notice_type: str | None) -> BankruptcyStage | None:
    """Стадія, яку називає вид оголошення; None — аукціон, збори кредиторів чи невідомий вид."""
    return STAGES.get(" ".join((notice_type or "").lower().split()))


def most_common(counts: Counter[str]) -> str | None:
    """Найчастіше значення; за рівності — перше за абеткою, щоб результат не залежав від порядку."""
    return min(counts, key=lambda value: (-counts[value], value)) if counts else None


def bankruptcy_case(rows: list[BankruptcyRow]) -> BankruptcyCase:
    """Групи оголошень однієї справи -> справа: стадія, дати, кількість оголошень."""
    courts: Counter[str] = Counter()
    staged: list[tuple[date, int, BankruptcyStage]] = []
    for row in rows:
        if row.court_name:
            courts[row.court_name] += row.count
        stage = stage_of(row.notice_type)
        if stage is not None:
            staged.append((row.last_on or date.min, STAGE_ORDER[stage], stage))
    latest = max(staged, default=None)
    firsts = [row.first_on for row in rows if row.first_on]
    lasts = [row.last_on for row in rows if row.last_on]
    return BankruptcyCase(
        number=rows[0].case_number,
        court=most_common(courts),
        stage=latest[2] if latest else None,
        stage_on=latest[0] if latest and latest[0] != date.min else None,
        first_notice_on=min(firsts, default=None),
        last_notice_on=max(lasts, default=None),
        notices=sum(row.count for row in rows),
        auctions=sum(row.count for row in rows if AUCTION in (row.notice_type or "").lower()),
    )


def bankruptcy_facts(
    rows: Iterable[BankruptcyRow], edr_name: str | None, as_of: date
) -> tuple[Fact, ...]:
    """Факти про справи про банкрутство, від справи з найновішим оголошенням.

    Немає оголошень — фактів немає: стан групи «перевірено» каже, що справ не знайдено.
    edr_name — назва з ЄДР; кода немає в ЄДР — None, і назви не порівнюються.
    """
    by_case: dict[str | None, list[BankruptcyRow]] = {}
    names: Counter[str] = Counter()
    for row in rows:
        by_case.setdefault(row.case_number, []).append(row)
        if row.firm_name:
            names[row.firm_name] += row.count
    cases = sorted(
        (bankruptcy_case(group) for group in by_case.values()),
        key=lambda case: (case.last_notice_on or date.min, case.number or ""),
        reverse=True,
    )
    facts = [Fact(FactKind.BANKRUPTCY_CASE, case, Source.BANKRUPTCY, as_of) for case in cases]
    # Код у ДСА — з оголошення суду: назва, не схожа на ЄДР, — «можливий збіг» (правила, 4.11).
    subject = most_common(names)
    if edr_name and subject and names_differ(subject, edr_name):
        facts.append(Fact(FactKind.BANKRUPTCY_NAME_MISMATCH, subject, Source.BANKRUPTCY, as_of))
    return tuple(facts)
