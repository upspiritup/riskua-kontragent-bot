"""Хто це: вибраний запис ЄДР -> факти групи identity.

Тексти STAN перетворюються на коди CompanyState тут, бо в domain/ кирилиці немає
(правила, розділ 4.8). Порожнє поле реєстру факту не дає: правило побачить, що даних немає.
"""

from __future__ import annotations

import logging
from datetime import date

from riskua.db.lookup import BranchParentRow, CompanyRow
from riskua.domain.models import CompanyState, Fact, FactKind, FactValue, Person, Source

log = logging.getLogger(__name__)

# STAN -> код. У повному ЄДР рівно ці 8 текстів (сервер, 21.12.2026, 2 022 780 записів).
STATE_CODES = {
    "зареєстровано": CompanyState.REGISTERED,
    "зареєстровано, свідоцтво про державну реєстрацію недійсне": (
        CompanyState.REGISTERED_CERTIFICATE_INVALID
    ),
    "в стані припинення": CompanyState.TERMINATING,
    "припинено": CompanyState.TERMINATED,
    "скасовано": CompanyState.CANCELLED,
    "порушено справу про банкрутство": CompanyState.BANKRUPTCY,
    "порушено справу про банкрутство (санація)": CompanyState.BANKRUPTCY_SANATION,
    "архівний": CompanyState.ARCHIVED,
}
# Нечинні записи програють чинним, коли код має кілька записів (рішення 1 у docs/tasks/1.6.md).
# «В стані припинення» і банкрутство — чинні: юрособа ще існує.
INACTIVE = frozenset({CompanyState.TERMINATED, CompanyState.CANCELLED, CompanyState.ARCHIVED})
INACTIVE_STATES = tuple(text for text, code in STATE_CODES.items() if code in INACTIVE)


def company_state(text: str, edrpou: str) -> CompanyState:
    """Код стану з тексту STAN; невідомий текст — UNKNOWN і подія в журналі."""
    code = STATE_CODES.get(text.strip().lower())
    if code is None:
        # У журнал — лише код ЄДРПОУ (правила, розділ 11); текст видно в базі за цим кодом.
        log.warning("edr_unknown_state", extra={"edrpou": edrpou})
        return CompanyState.UNKNOWN
    return code


def identity_facts(
    company: CompanyRow | None, as_of: date, parent: BranchParentRow | None = None
) -> tuple[Fact, ...]:
    """Факти групи identity; кода немає в ЄДР — company_not_found.

    parent — головна юрособа, якщо код не юрособи, а її відокремленого підрозділу.
    """
    if company is None:
        missing = Fact(FactKind.COMPANY_NOT_FOUND, True, Source.EDR, as_of)
        if parent is None:
            return (missing,)
        owner = Person(parent.name, code=parent.edrpou)
        return (missing, Fact(FactKind.BRANCH_OF, owner, Source.EDR, as_of))
    managing = company.managing_body_name or company.managing_body_code
    values: dict[FactKind, FactValue] = {
        FactKind.NAME: company.name,
        FactKind.SHORT_NAME: company.short_name,
        FactKind.LEGAL_FORM: company.legal_form,
        FactKind.STATE: company_state(company.state, company.edrpou) if company.state else None,
        FactKind.REGISTERED_ON: company.registered_on,
        FactKind.AUTHORIZED_CAPITAL: company.authorized_capital,
        FactKind.TERMINATED_ON: company.terminated_on,
        FactKind.TERMINATION_STARTED_ON: company.termination_started_on,
        FactKind.TERMINATION_REASON: company.termination_reason,
        FactKind.BANKRUPTCY_ON: company.bankruptcy_on,
        FactKind.BANKRUPTCY_STATE: company.bankruptcy_state,
        FactKind.TAX_REGISTERED_ON: company.tax_registered_on,
        FactKind.TAX_DEREGISTERED_ON: company.tax_deregistered_on,
        FactKind.SSC_REGISTERED_ON: company.ssc_registered_on,
        FactKind.SSC_DEREGISTERED_ON: company.ssc_deregistered_on,
        FactKind.CREDITOR_CLAIMS_UNTIL: company.creditor_claims_until,
        FactKind.TERMINATION_CANCELLED_ON: company.termination_cancelled_on,
        FactKind.MANAGING_BODY: (
            Person(managing, code=company.managing_body_code) if managing else None
        ),
        FactKind.BRANCH_COUNT: company.branches or None,
        # Інші записи того самого коду (рішення 1): лише кількість, і лише коли вони є.
        FactKind.EDR_OTHER_RECORDS: company.other_records or None,
    }
    return tuple(
        Fact(kind, value, Source.EDR, as_of)
        for kind, value in values.items()
        if value is not None and value != ""
    )
