"""Санкції і порушення: рішення АМКУ про змову на торгах -> факти групи sanctions.

Санкцій РНБО ще немає: відповіді на лист від 05.12.2026 немає, тож група має стан «не
підключено» за РНБО (рішення 4 у docs/tasks/1.6.md). Описи — docs/sources/amcu.md.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date

from riskua.db.lookup import AmcuRow
from riskua.domain.models import (
    AmcuDecision,
    CheckState,
    Coverage,
    Fact,
    FactKind,
    Group,
    Source,
)
from riskua.facts.text import names_differ

NOT_CONNECTED = "source_not_connected"
NSDC_COVERAGE = Coverage(
    Group.SANCTIONS, Source.SANCTIONS_NSDC, CheckState.NOT_CONNECTED, reason=NOT_CONNECTED
)

# «Можливо скасоване» — коли в тексті суду чи перегляду є «скасува» або «недійсн» і немає
# «без змін» чи «відмов» у тому самому полі (рішення власника, 21.12.2026: варіант A). Тексти —
# історія кількох інстанцій вільним текстом; правило обережне: з 333 рядків із текстом суду
# так позначено 5. Рішення, де суд хоч раз став на бік компанії, але остання інстанція —
# невідомо яка, лишаються чинними й показуються як оскаржені (appealed).
OVERTURNED = re.compile(r"скасува|недійсн", re.IGNORECASE)
UPHELD = re.compile(r"без змін|відмов", re.IGNORECASE)
NUMBER_NOISE = re.compile(r"[\s№]")


def overturned(text: str | None) -> bool:
    """Чи каже текст суду чи перегляду, що рішення АМКУ, схоже, скасовано."""
    return bool(text and OVERTURNED.search(text) and not UPHELD.search(text))


def decision_key(row: AmcuRow) -> tuple[str, date]:
    """Те саме рішення в різних рядках: номер без «№» і пробілів, дата (як ingest/amcu.py)."""
    return NUMBER_NOISE.sub("", row.decision_number or "").lower(), row.decision_date


def decision(rows: list[AmcuRow]) -> AmcuDecision:
    """Рядки одного рішення (кілька судів) -> одне рішення."""
    first = rows[0]
    return AmcuDecision(
        number=first.decision_number,
        decided_on=first.decision_date,
        authority=first.authority,
        appealed=any(row.court_case or row.review_number for row in rows),
        overturned=any(
            overturned(row.court_result) or overturned(row.review_result) for row in rows
        ),
    )


def amcu_facts(rows: Iterable[AmcuRow], edr_name: str | None, as_of: date) -> tuple[Fact, ...]:
    """Факти про рішення АМКУ, усі, а не лише за три роки: строк — умова правила (1.7).

    edr_name — назва з ЄДР; кода немає в ЄДР — None, і назви не порівнюються.
    """
    decisions: dict[tuple[str, date], list[AmcuRow]] = {}
    names: Counter[str] = Counter()
    for row in rows:
        decisions.setdefault(decision_key(row), []).append(row)
        if row.subject_name:
            names[row.subject_name] += 1
    facts = [
        Fact(FactKind.AMCU_DECISION, decision(group), Source.AMCU, as_of)
        for group in decisions.values()
    ]
    # Коди в АМКУ вносять вручну: назва, не схожа на ЄДР, — «можливий збіг» (правила, 4.11).
    subject = min(names, key=lambda name: (-names[name], name)) if names else None
    if edr_name and subject and names_differ(subject, edr_name):
        facts.append(Fact(FactKind.AMCU_NAME_MISMATCH, subject, Source.AMCU, as_of))
    return tuple(facts)
