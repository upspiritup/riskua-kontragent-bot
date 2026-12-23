"""Хто за цим стоїть: особи вибраного запису ЄДР і їхні зв'язки -> факти групи ownership.

Країну зведено до коду Country: сигналу «засновник чи бенефіціар із РФ або Білорусі» (1.11)
досить UA, RU, BY, OTHER і UNKNOWN. Членів керівних органів (member) у фактах немає: їх не
читає жодне правило, а джерело без правила не додається (правила, розділ 2).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import date

from riskua.db.lookup import LinkedCompanyRow, PersonLinkRow, PersonRow
from riskua.domain.models import (
    CompanyState,
    Country,
    Fact,
    FactKind,
    LinkedCompany,
    Person,
    PersonCompanies,
    Source,
)
from riskua.facts.identity import INACTIVE, STATE_CODES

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
# Зв'язки (крок Д4): кого шукати в інших компаніях — спершу керівників, далі бенефіціарів і
# засновників. Більше 20 ПІБ чи кодів не шукаємо: у колишніх колгоспів сотні засновників, а
# запит перевірки має вкластися у 2 с (правила, розділ 6).
LINK_ROLES = ("signer", "beneficiary", "founder")
MAX_LINKED_NAMES = 20
MAX_LINKED_CODES = 20
TERMINATING = frozenset({CompanyState.TERMINATING})
BANKRUPT = frozenset({CompanyState.BANKRUPTCY, CompanyState.BANKRUPTCY_SANATION})
ACTIVE = frozenset({CompanyState.REGISTERED, CompanyState.REGISTERED_CERTIFICATE_INVALID})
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


def name_key(name: str) -> str:
    """ПІБ для пошуку: великими літерами, без зайвих пробілів (як upper(name) у базі)."""
    return " ".join(name.split()).upper()


def link_targets(rows: Sequence[PersonRow]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Кого шукати: ПІБ людей (керівники, бенефіціари, засновники) і коди засновників-юросіб."""
    keys: dict[str, None] = {}
    for role in LINK_ROLES:
        for row in rows:
            if row.role == role and row.name and not row.code:
                keys.setdefault(name_key(row.name))
    codes = dict.fromkeys(row.code for row in rows if row.role == "founder" and row.code)
    return tuple(keys)[:MAX_LINKED_NAMES], tuple(codes)[:MAX_LINKED_CODES]


def state_of(text: str | None) -> CompanyState:
    """Код стану пов'язаної компанії; невідомий текст — UNKNOWN без запису в журнал."""
    return STATE_CODES.get((text or "").strip().lower(), CompanyState.UNKNOWN)


def person_companies(name: str, rows: Iterable[PersonLinkRow]) -> PersonCompanies:
    """Рядки одного ПІБ -> скільки інших компаній і в яких станах."""
    total, counts = 0, {CompanyState.UNKNOWN: 0}
    for row in rows:
        if row.total:
            total = row.companies
        else:
            state = state_of(row.state)
            counts[state] = counts.get(state, 0) + row.companies

    def among(states: frozenset[CompanyState]) -> int:
        return sum(count for state, count in counts.items() if state in states)

    return PersonCompanies(
        name=name,
        companies=total,
        active=among(ACTIVE),
        terminating=among(TERMINATING),
        terminated=among(INACTIVE),
        bankrupt=among(BANKRUPT),
    )


def link_facts(
    persons: Iterable[PersonRow],
    people: Iterable[PersonLinkRow],
    companies: Iterable[LinkedCompanyRow],
    as_of: date,
) -> tuple[Fact, ...]:
    """Факти зв'язків: інші компанії людей (лише коли вони є) і стан засновників-юросіб."""
    names = {name_key(row.name): row.name for row in persons if row.name and not row.code}
    by_key: dict[str, list[PersonLinkRow]] = {}
    for row in people:
        by_key.setdefault(row.name_key, []).append(row)
    facts = [
        Fact(
            FactKind.PERSON_COMPANIES,
            person_companies(names.get(key, key), rows),
            Source.EDR,
            as_of,
        )
        for key, rows in by_key.items()
    ]
    for company in companies:
        value = LinkedCompany(
            code=company.edrpou,
            name=company.name,
            state=state_of(company.state),
            terminated_on=company.terminated_on,
            bankruptcy_on=company.bankruptcy_on,
        )
        facts.append(Fact(FactKind.FOUNDER_COMPANY, value, Source.EDR, as_of))
    return tuple(facts)
