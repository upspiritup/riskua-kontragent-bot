"""Хто за цим стоїть: особи вибраного запису ЄДР -> факти групи ownership.

Країну зведено до коду Country: сигналу «засновник чи бенефіціар із РФ або Білорусі» (1.11)
досить UA, RU, BY, OTHER і UNKNOWN. Членів керівних органів (member) у фактах немає: їх не
читає жодне правило, а джерело без правила не додається (правила, розділ 2).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date

from riskua.db.lookup import PersonRow
from riskua.domain.models import Country, Fact, FactKind, Person, Source

# Написання в company_persons.country (сервер, 21.12.2026): РФ і Білорусь — лише так, без
# латиниці, «РФ» чи «Беларусь». Решта непорожніх — OTHER, порожні (старі записи без
# громадянства: 24 % засновників, 14,5 % бенефіціарів) — UNKNOWN.
COUNTRY_CODES = {
    "україна": Country.UA,
    "російська федерація": Country.RU,
    "білорусь": Country.BY,
}
# Кілька країн через кому («Сербія, Російська Федерація» — 4 записи, «Ізраїль, Білорусь»,
# «Білорусь, Україна»): громадянство РФ чи Білорусі важить найбільше, а «X, Україна» — OTHER.
COUNTRY_PRIORITY = (Country.RU, Country.BY, Country.OTHER, Country.UA)

ROLE_KINDS = {
    "signer": FactKind.SIGNER,
    "founder": FactKind.FOUNDER,
    "beneficiary": FactKind.BENEFICIARY,
    "predecessor": FactKind.PREDECESSOR,
    "assignee": FactKind.ASSIGNEE,
}
# Країна в реєстрі є лише в засновників (громадянство чи резидентство) і бенефіціарів.
ROLES_WITH_COUNTRY = frozenset({"founder", "beneficiary"})
# Бенефіціара не вказано: «причина відсутності: …» (docs/sources/edr.md, «Як записано осіб»).
ABSENCE_PREFIX = re.compile(r"^\s*причина відсутності\s*:\s*", re.IGNORECASE)


def country_code(text: str | None) -> Country:
    """Країна з реєстру -> код; кілька країн через кому — за COUNTRY_PRIORITY."""
    parts = (part.strip().lower() for part in (text or "").split(","))
    codes = {COUNTRY_CODES.get(part, Country.OTHER) for part in parts if part}
    return next((code for code in COUNTRY_PRIORITY if code in codes), Country.UNKNOWN)


def person_fact(row: PersonRow, as_of: date) -> Fact | None:
    """Факт про особу; None — роль без правила або запис без імені, що не є бенефіціаром."""
    kind = ROLE_KINDS.get(row.role)
    if kind is None:
        return None
    if row.name is None:
        if kind is not FactKind.BENEFICIARY:
            return None
        reason = ABSENCE_PREFIX.sub("", row.raw or "").strip() or None
        return Fact(FactKind.BENEFICIARY_ABSENT, reason, Source.EDR, as_of)
    person = Person(
        name=row.name,
        position=row.position,
        code=row.code,
        country=country_code(row.country) if row.role in ROLES_WITH_COUNTRY else None,
        share_percent=row.share_percent,
        contribution=row.contribution,
    )
    return Fact(kind, person, Source.EDR, as_of)


def ownership_facts(rows: Iterable[PersonRow], as_of: date) -> tuple[Fact, ...]:
    """Факти групи ownership у порядку рядків."""
    facts = (person_fact(row, as_of) for row in rows)
    return tuple(fact for fact in facts if fact is not None)
