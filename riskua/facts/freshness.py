"""Свіжість набору -> стан перевірки групи (Coverage).

Коли набір застарів — правила, розділ 6, і docs/decisions.md (21.12.2026): ЄДР і боржники —
коли давно не було вдалої перевірки джерела, АМКУ — коли старий сам знімок. Застарілий набір
лише позначається: факти з нього збираються, а «станом на» — дата файла, як і для свіжого.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from riskua.db.lookup import Freshness
from riskua.domain.models import CheckState, Coverage, Group, Source

# ЄДР оновлюється щотижня: два тижні без вдалої перевірки — зупинилося наше завантаження.
EDR_MAX_DAYS = 14
# Боржники — щодня: дві доби.
DEBTORS_MAX_DAYS = 2
# Знімок АМКУ власник кладе раз на місяць; «два місяці» — рішення 0.3 (docs/decisions.md).
AMCU_MAX_DAYS = 62
# Оголошення ДСА про банкрутство — щодня, як боржники: дві доби.
BANKRUPTCY_MAX_DAYS = 2
# Фінзвітність Держстат оновлює приблизно щомісяця, а ми перевіряємо щоночі: два місяці
# без вдалої перевірки — два цикли оновлення джерела, як для АМКУ.
FINSTAT_MAX_DAYS = 62

NEVER_LOADED = "dataset_never_loaded"


@dataclass(frozen=True, slots=True)
class Staleness:
    """Коли набір застарів: скільки діб і від якої дати їх міряти."""

    max_days: int
    # Від дати файла — лише для файлів власника: там unchanged нічого не доводить.
    by_file_date: bool = False


STALENESS = {
    Source.EDR: Staleness(EDR_MAX_DAYS),
    Source.DEBTORS: Staleness(DEBTORS_MAX_DAYS),
    Source.AMCU: Staleness(AMCU_MAX_DAYS, by_file_date=True),
    Source.BANKRUPTCY: Staleness(BANKRUPTCY_MAX_DAYS),
    Source.FINSTAT: Staleness(FINSTAT_MAX_DAYS),
}


def coverage(group: Group, source: Source, freshness: Freshness, today: date) -> Coverage:
    """Стан групи за набором: checked, stale або unavailable, якщо набір ще не вантажили."""
    if freshness.file_date is None or freshness.checked_on is None:
        return Coverage(group, source, CheckState.UNAVAILABLE, reason=NEVER_LOADED)
    rule = STALENESS[source]
    since = freshness.file_date if rule.by_file_date else freshness.checked_on
    stale = (today - since).days > rule.max_days
    state = CheckState.STALE if stale else CheckState.CHECKED
    return Coverage(group, source, state, as_of=freshness.file_date)
