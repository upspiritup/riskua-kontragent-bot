"""Факти, прапорці й справа: спільна мова пакетів facts/, domain/rules/ і report/.

Тут лише коди англійською (правила, розділ 4.8): значення з джерел перетворює на коди facts/,
а текст для людей дає report/. Лише стандартна бібліотека.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from riskua.domain.finstat import FinancialReport


class Group(StrEnum):
    """Сім груп фактів, правил і розділів звіту (правила, розділ 2)."""

    IDENTITY = "identity"
    OWNERSHIP = "ownership"
    DEBTS = "debts"
    COURTS = "courts"
    SANCTIONS = "sanctions"
    ACTIVITY = "activity"
    WEBSITE = "website"


class Source(StrEnum):
    """Звідки факт. Код набору збігається з його назвою в dataset_runs."""

    EDR = "edr"
    DEBTORS = "debtors"
    AMCU = "amcu"
    BANKRUPTCY = "bankruptcy"  # оголошення ДСА у справах про банкрутство
    FINSTAT = "finstat"  # фінансова звітність підприємств, Держстат
    SANCTIONS_NSDC = "sanctions_nsdc"
    COURT_CASES = "court_cases"  # судові справи ДСА, ще не підключено (docs/dossier.md, Д10)


class CheckState(StrEnum):
    """Чи вдалося перевірити групу за одним джерелом."""

    CHECKED = "checked"
    UNAVAILABLE = "unavailable"  # база чи джерело не відповіли або набір ще не вантажили
    STALE = "stale"  # набір застарів (правила, розділ 6)
    NOT_CONNECTED = "not_connected"  # джерела ще немає в проєкті


class CompanyState(StrEnum):
    """Стан юрособи в ЄДР: поле STAN (docs/sources/edr.md)."""

    REGISTERED = "registered"
    REGISTERED_CERTIFICATE_INVALID = "registered_certificate_invalid"
    TERMINATING = "terminating"
    TERMINATED = "terminated"
    CANCELLED = "cancelled"
    BANKRUPTCY = "bankruptcy"
    BANKRUPTCY_SANATION = "bankruptcy_sanation"
    ARCHIVED = "archived"
    UNKNOWN = "unknown"  # тексту немає у відповідності в facts/identity.py


class Country(StrEnum):
    """Країна особи з ЄДР. Окремо — лише ті, що потрібні правилам: сигнал «РФ чи Білорусь»."""

    UA = "UA"
    RU = "RU"
    BY = "BY"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"  # країни в записі немає або вона не розібралася


class PublisherKind(StrEnum):
    """Хто видав виконавчий документ (рішення 2 у docs/tasks/1.6.md)."""

    COURT = "court"
    TAX = "tax"  # ДПС і її попередники
    PENSION = "pension"  # Пенсійний фонд
    OTHER = "other"


class DebtCategory(StrEnum):
    """Клас категорії стягнення VD_CAT; відповідність текстів — у facts/debts.py."""

    STATE_BUDGET = "state_budget"
    WAGES = "wages"
    COURT_FEE = "court_fee"
    ENFORCEMENT_FEE = "enforcement_fee"
    UTILITIES = "utilities"
    CREDIT = "credit"
    PROPERTY = "property"  # звернення стягнення на майно
    ADMIN_FINE = "admin_fine"
    OTHER = "other"


class BankruptcyStage(StrEnum):
    """Стадія справи про банкрутство за видом оголошення ДСА; відповідність — facts/courts.py."""

    PREVENTIVE = "preventive"  # превентивна реструктуризація, ще не справа про банкрутство
    OPENED = "opened"  # відкрито провадження: розпорядження майном
    SANATION = "sanation"  # санація, зокрема план санації до відкриття справи
    LIQUIDATION = "liquidation"  # визнано банкрутом, ліквідаційна процедура


class FactKind(StrEnum):
    """Вид факту. Кожен належить одній групі — FACT_GROUPS."""

    # Запис ЄДР, вибраний для звіту.
    COMPANY_NOT_FOUND = "company_not_found"
    NAME = "name"
    SHORT_NAME = "short_name"
    LEGAL_FORM = "legal_form"
    STATE = "state"
    REGISTERED_ON = "registered_on"
    AUTHORIZED_CAPITAL = "authorized_capital"
    TERMINATED_ON = "terminated_on"
    TERMINATION_STARTED_ON = "termination_started_on"
    TERMINATION_REASON = "termination_reason"
    BANKRUPTCY_ON = "bankruptcy_on"
    BANKRUPTCY_STATE = "bankruptcy_state"
    TAX_REGISTERED_ON = "tax_registered_on"
    TAX_DEREGISTERED_ON = "tax_deregistered_on"
    SSC_REGISTERED_ON = "ssc_registered_on"  # облік у реєстрі платників єдиного внеску
    SSC_DEREGISTERED_ON = "ssc_deregistered_on"
    CREDITOR_CLAIMS_UNTIL = "creditor_claims_until"  # строк вимог кредиторів при припиненні
    TERMINATION_CANCELLED_ON = "termination_cancelled_on"
    MANAGING_BODY = "managing_body"  # орган управління держпідприємством
    BRANCH_COUNT = "branch_count"
    BRANCH_OF = "branch_of"  # код — відокремлений підрозділ цієї юрособи
    EDR_OTHER_RECORDS = "edr_other_records"
    # Особи вибраного запису ЄДР.
    SIGNER = "signer"
    FOUNDER = "founder"
    BENEFICIARY = "beneficiary"
    BENEFICIARY_ABSENT = "beneficiary_absent"
    PREDECESSOR = "predecessor"
    ASSIGNEE = "assignee"
    # Зв'язки (крок Д4): інші компанії людей за ПІБ, стан засновників-юросіб за кодом.
    PERSON_COMPANIES = "person_companies"
    FOUNDER_COMPANY = "founder_company"
    # Відкриті виконавчі провадження.
    ENFORCEMENT_TOTAL = "enforcement_total"
    ENFORCEMENT_BY_CATEGORY = "enforcement_by_category"
    ENFORCEMENT_BY_PUBLISHER = "enforcement_by_publisher"
    DEBTOR_NAME_MISMATCH = "debtor_name_mismatch"
    # Рішення АМКУ про змову на торгах.
    AMCU_DECISION = "amcu_decision"
    AMCU_NAME_MISMATCH = "amcu_name_mismatch"
    # Справи про банкрутство з оголошень ДСА.
    BANKRUPTCY_CASE = "bankruptcy_case"
    BANKRUPTCY_NAME_MISMATCH = "bankruptcy_name_mismatch"
    # Фінзвітність Держстату: останній звіт за кожен звітний рік.
    FINANCIAL_REPORT = "financial_report"


FACT_GROUPS: Mapping[FactKind, Group] = {
    FactKind.COMPANY_NOT_FOUND: Group.IDENTITY,
    FactKind.NAME: Group.IDENTITY,
    FactKind.SHORT_NAME: Group.IDENTITY,
    FactKind.LEGAL_FORM: Group.IDENTITY,
    FactKind.STATE: Group.IDENTITY,
    FactKind.REGISTERED_ON: Group.IDENTITY,
    FactKind.AUTHORIZED_CAPITAL: Group.IDENTITY,
    FactKind.TERMINATED_ON: Group.IDENTITY,
    FactKind.TERMINATION_STARTED_ON: Group.IDENTITY,
    FactKind.TERMINATION_REASON: Group.IDENTITY,
    FactKind.BANKRUPTCY_ON: Group.IDENTITY,
    FactKind.BANKRUPTCY_STATE: Group.IDENTITY,
    FactKind.TAX_REGISTERED_ON: Group.IDENTITY,
    FactKind.TAX_DEREGISTERED_ON: Group.IDENTITY,
    FactKind.SSC_REGISTERED_ON: Group.IDENTITY,
    FactKind.SSC_DEREGISTERED_ON: Group.IDENTITY,
    FactKind.CREDITOR_CLAIMS_UNTIL: Group.IDENTITY,
    FactKind.TERMINATION_CANCELLED_ON: Group.IDENTITY,
    FactKind.MANAGING_BODY: Group.IDENTITY,
    FactKind.BRANCH_COUNT: Group.IDENTITY,
    FactKind.BRANCH_OF: Group.IDENTITY,
    FactKind.EDR_OTHER_RECORDS: Group.IDENTITY,
    FactKind.SIGNER: Group.OWNERSHIP,
    FactKind.FOUNDER: Group.OWNERSHIP,
    FactKind.BENEFICIARY: Group.OWNERSHIP,
    FactKind.BENEFICIARY_ABSENT: Group.OWNERSHIP,
    FactKind.PREDECESSOR: Group.OWNERSHIP,
    FactKind.ASSIGNEE: Group.OWNERSHIP,
    FactKind.PERSON_COMPANIES: Group.OWNERSHIP,
    FactKind.FOUNDER_COMPANY: Group.OWNERSHIP,
    FactKind.ENFORCEMENT_TOTAL: Group.DEBTS,
    FactKind.ENFORCEMENT_BY_CATEGORY: Group.DEBTS,
    FactKind.ENFORCEMENT_BY_PUBLISHER: Group.DEBTS,
    FactKind.DEBTOR_NAME_MISMATCH: Group.DEBTS,
    FactKind.AMCU_DECISION: Group.SANCTIONS,
    FactKind.AMCU_NAME_MISMATCH: Group.SANCTIONS,
    FactKind.BANKRUPTCY_CASE: Group.COURTS,
    FactKind.BANKRUPTCY_NAME_MISMATCH: Group.COURTS,
    FactKind.FINANCIAL_REPORT: Group.ACTIVITY,
}

# Значення факту. Складені факти — невеликі класи нижче, а не словники: поля видно в коді.
type FactValue = (
    str
    | int
    | Decimal
    | date
    | bool
    | Person
    | DebtGroup
    | AmcuDecision
    | BankruptcyCase
    | FinancialReport
    | PersonCompanies
    | LinkedCompany
    | tuple[FactValue, ...]
    | Mapping[str, FactValue]
    | None
)


@dataclass(frozen=True, slots=True)
class Person:
    """Особа чи юрособа з ЄДР: підписант, засновник, бенефіціар, попередник, правонаступник,
    орган управління держпідприємством, головна юрособа підрозділу.

    Заповнено те, що реєстр має для цієї ролі і що розібралося; решта — None.
    """

    name: str
    position: str | None = None  # підписант: його роль
    code: str | None = None  # код ЄДРПОУ юрособи
    country: Country | None = None
    share_percent: Decimal | None = None  # бенефіціар, %
    contribution: Decimal | None = None  # засновник, грн


@dataclass(frozen=True, slots=True)
class DebtGroup:
    """Скільки відкритих проваджень має клас: категорії стягнення чи того, хто видав документ."""

    kind: DebtCategory | PublisherKind
    count: int


@dataclass(frozen=True, slots=True)
class AmcuDecision:
    """Рішення АМКУ про змову на торгах: одне, скільки б судів його не розглядало.

    overturned — суд чи перегляд, схоже, скасував рішення: звіт пише «оскаржене, можливо
    скасоване», і на бал воно не впливає (рішення 3 у docs/tasks/1.6.md).
    """

    number: str | None
    decided_on: date
    authority: str | None
    appealed: bool  # є судова справа чи перегляд органом Комітету
    overturned: bool


@dataclass(frozen=True, slots=True)
class PersonCompanies:
    """Інші компанії, де є людина з тим самим ПІБ: «можливий збіг» (правила, розділ 4.11).

    Тезки роздувають лічильники: ПІБ без податкового номера не розрізняє людей. Компанію з
    кількома записами ЄДР лічильники станів можуть рахувати двічі; companies — без повторів.
    """

    name: str
    companies: int
    active: int  # зареєстровано, зокрема зі свідоцтвом, що стало недійсним
    terminating: int
    terminated: int  # припинено, скасовано, архівний
    bankrupt: int  # порушено справу про банкрутство, зокрема санація


@dataclass(frozen=True, slots=True)
class LinkedCompany:
    """Засновник-юрособа: її запис ЄДР за кодом."""

    code: str
    name: str
    state: CompanyState
    terminated_on: date | None
    bankruptcy_on: date | None


@dataclass(frozen=True, slots=True)
class BankruptcyCase:
    """Справа про банкрутство: усі оголошення ДСА з одним номером справи.

    stage — стадія з найновішого оголошення, що її називає; None — були лише аукціони чи збори
    кредиторів. Оголошень про закриття справи в наборі немає (docs/sources/bankruptcy.md): справа
    може бути вже закрита, тож звіт показує last_notice_on.
    """

    number: str | None
    court: str | None
    stage: BankruptcyStage | None
    stage_on: date | None  # дата оголошення, з якого стадія
    first_notice_on: date | None
    last_notice_on: date | None
    notices: int  # усі оголошення справи
    auctions: int  # з них — про аукціони з продажу майна


@dataclass(frozen=True, slots=True)
class Fact:
    """Одне твердження джерела про компанію: що, яке значення, звідки і станом на коли.

    as_of — дата, від якої звіт пише «станом на»: для наборів це дата файла в джерелі.
    """

    kind: FactKind
    value: FactValue
    source: Source
    as_of: date
    url: str | None = None

    def __post_init__(self) -> None:
        # Значення приходять із бази, де колонка може бути NULL, а типи під час роботи ніхто не
        # перевіряє. Факт без джерела чи дати не створюється (правила, розділ 4.1).
        source: object = self.source
        as_of: object = self.as_of
        if not isinstance(source, Source) or not isinstance(as_of, date):
            raise ValueError(f"fact {self.kind} needs source and as_of: {source!r}, {as_of!r}")


@dataclass(frozen=True, slots=True)
class Coverage:
    """Чи вдалося перевірити групу за одним джерелом і станом на коли.

    reason — код причини, коли групу перевірити не вдалося (dataset_never_loaded тощо).
    """

    group: Group
    source: Source
    state: CheckState
    as_of: date | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Flag:
    """Сигнал ризику від правила: код, група і види фактів, на яких він стоїть."""

    code: str
    group: Group
    evidence: tuple[FactKind, ...] = ()


# Порядок «гіршості»: група з кількома джерелами бере перший стан, який має хоч одне з них.
WORST_FIRST = (CheckState.UNAVAILABLE, CheckState.STALE, CheckState.NOT_CONNECTED)


@dataclass(frozen=True, slots=True)
class Case:
    """Усе, що правила знають про компанію: факти, стан перевірки груп і дата «сьогодні».

    Правило не читає годинник (правила, розділ 4.3): «сьогодні» приходить у справі.
    """

    edrpou: str
    today: date
    facts: tuple[Fact, ...] = ()
    coverage: tuple[Coverage, ...] = ()

    def of(self, kind: FactKind) -> tuple[Fact, ...]:
        """Усі факти цього виду в порядку збору."""
        return tuple(fact for fact in self.facts if fact.kind == kind)

    def first(self, kind: FactKind) -> Fact | None:
        """Перший факт цього виду; None — даних немає."""
        return next((fact for fact in self.facts if fact.kind == kind), None)

    def state(self, group: Group) -> CheckState:
        """Стан групи: checked, лише коли перевірено кожне її джерело.

        Інакше — найгірший стан серед джерел, а група без жодного джерела — not_connected.
        Звіт (правила, розділ 4.5): прапорець — «є сигнал», checked без прапорця — «сигналів
        немає», решта — «перевірити не вдалося».
        """
        states = {item.state for item in self.coverage if item.group == group}
        if not states:
            return CheckState.NOT_CONNECTED
        return next((state for state in WORST_FIRST if state in states), CheckState.CHECKED)
