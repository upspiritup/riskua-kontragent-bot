"""Тести riskua/facts/debts.py: класи видавців і категорій, провадження у факти.

Назви видавців і тексти категорій — справжні значення з реєстру боржників на сервері
(21.12.2026); назви боржників вигадані.
"""

from __future__ import annotations

from datetime import date

import pytest

from riskua.db.lookup import DebtCountRow
from riskua.domain.models import DebtCategory, DebtGroup, Fact, FactKind, PublisherKind, Source
from riskua.facts.debts import debt_category, debt_facts, publisher_kind
from riskua.ingest.debtors import is_tax_publisher

AS_OF = date(2026, 11, 13)

PENSION = [
    "ГУ ПФУ в м. Києві",
    "Головне управління пенсійного фонду України в м. Києві",
    "ГОЛОВНЕ УПРАВЛІННЯ ПЕНСІЙНОГО ФОНДУ УКРАЇНИ В М.КИЄВІ",
    "Центральне об’єднане управління Пенсійного фонду України в м. Києва",
    "Центральне об`єднане управління ПФУ в м.Одесі",
    "Коломийське ОУПФУ",
    "УПФУ",
    "ГУПФУ в Одеській області",
    "ЦОУ ПФУ в м. Києві",
    "Головне управління пенсійного фонду України в івано-Франківській області.",
    "ГУ ПФ України в м. Києва",
    "ГУ ПФ у Львівській області",
    "Управління Пенсійоного фонду України у Вознесенівському районі",
    "Головне управління Пенсіного фонду України в Чернігівській обл.",
    "Головне управління Пенсйного фонду України у Львівській області",
    "Центральне об'єднане управління пенсіонного фонду України в м.Одесі",
    "Головне управління Пенсівйного фонду України в Дніпропетровській області",
    "Управління пенсійого фонду в Олевському районі",
]
COURTS = [
    "Господарський суд м. Києва",
    "Окружний адміністративний суд міста Києва",
    "Хмельницький окружний адмінсуд",
    "Шумський райсуд",
    "Шосткинський міськрайсуд",
    "ХОАС",
    "ТОАС",
    "Печерський р/с м. Києва",
]
TAX = [
    "ГУ ДПС у м. Києві",
    "Головне управління ДПС у м.Києві",
    "Печерська ОДПІ",
    "ДПI у Шевченківському районі",  # латинська I
    "Міндоходів у Київській області",
]
OTHER = [
    "Державна служба України з безпеки на транспорті",
    "Укртрансбезпека",
    "комісія по трудових спорах",
    "Національна комісія з цінних паперів та фондового ринку",
    "Антимонопольний комітет України",
    "Богунський ВДВС",
    "ПФЦ",  # незрозуміло, що це: не Пенсійний фонд
    "Адміністрація судноплавства",
    None,
]


@pytest.mark.parametrize("publisher", PENSION)
def test_pension_fund(publisher):
    assert publisher_kind(publisher) == PublisherKind.PENSION


@pytest.mark.parametrize("publisher", COURTS)
def test_court(publisher):
    assert publisher_kind(publisher) == PublisherKind.COURT


@pytest.mark.parametrize("publisher", TAX)
def test_tax(publisher):
    assert publisher_kind(publisher) == PublisherKind.TAX


@pytest.mark.parametrize("publisher", OTHER)
def test_other_publisher(publisher):
    assert publisher_kind(publisher) == PublisherKind.OTHER


@pytest.mark.parametrize("publisher", PENSION + COURTS + TAX + OTHER[:-1])
def test_tax_pattern_matches_ingest(publisher):
    # Шаблон ДПС повторено з ingest/debtors.py: обидва мусять давати той самий результат.
    assert (publisher_kind(publisher) == PublisherKind.TAX) == is_tax_publisher(publisher)


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        (
            "інші стягнення на користь державного бюджету (санкції, платежі, штрафи)",
            DebtCategory.STATE_BUDGET,
        ),
        ("стягнення коштів на користь держави", DebtCategory.STATE_BUDGET),
        ("стягнення коштів", DebtCategory.OTHER),
        ("документ, що не підпадає під згадані категорії", DebtCategory.OTHER),
        ("стягнення судового збору", DebtCategory.COURT_FEE),
        (
            "стягнення заборгованості із заробітної плати та інших платежів, "
            "пов’язаних з трудовими відносинами",
            DebtCategory.WAGES,
        ),
        ("стягнення заборгованості із заробітної плати", DebtCategory.WAGES),
        ("стягнення інших платежів, пов’язаних з трудовими відносинами", DebtCategory.WAGES),
        ("стягнення виконавчого збору", DebtCategory.ENFORCEMENT_FEE),
        ("стягнення витрат виконавчого провадження", DebtCategory.ENFORCEMENT_FEE),
        (
            "стягнення штрафів, накладених державним, приватним виконавцем",
            DebtCategory.ENFORCEMENT_FEE,
        ),
        ("стягнення основної винагороди приватного виконавця", DebtCategory.ENFORCEMENT_FEE),
        ("стягнення заборгованості з оплати комунальних послуг", DebtCategory.UTILITIES),
        ("стягнення заборгованості за кредитними зобов’язаннями", DebtCategory.CREDIT),
        ("звернення стягнення на майно, визначене виконавчим документом", DebtCategory.PROPERTY),
        ("звернення стягнення на майно", DebtCategory.PROPERTY),
        ("звернення стягнення на заставлене майно (предмет іпотеки)", DebtCategory.PROPERTY),
        ("стягнення на майно, визначене виконавчим документом", DebtCategory.PROPERTY),
        ("стягнення штрафів у справах про адміністративні правопорушення", DebtCategory.ADMIN_FINE),
        (
            "стягнення у справах про адміністративні правопорушення  "
            "(крім безпеки дорожнього руху)",
            DebtCategory.ADMIN_FINE,
        ),
        (
            "стягнення штрафів  у справах про адміністративні правопорушення "
            "у сфері безпеки дорожнього руху",
            DebtCategory.ADMIN_FINE,
        ),
        ("стягнення соціальних виплат", DebtCategory.OTHER),
        ("стягнення активів в дохід держави в кримінальному провадженні", DebtCategory.OTHER),
        ("поновлення на роботі", DebtCategory.OTHER),
        (
            "виконавчий документ, що не підлягає виконанню (не містить заходів примусового "
            "виконання або підлягає виконанню органами, що здійснюють казначейське "
            "обслуговування бюджетних коштів)",
            DebtCategory.OTHER,
        ),
        (None, DebtCategory.OTHER),
    ],
)
def test_debt_category(category, expected):
    assert debt_category(category) == expected


def row(category: str, publisher: str, count: int, name: str = "ТОВ «ПРИКЛАД»") -> DebtCountRow:
    return DebtCountRow(category=category, publisher=publisher, debtor_name=name, count=count)


def values(facts: tuple[Fact, ...], kind: FactKind) -> list:
    assert all((fact.source, fact.as_of) == (Source.DEBTORS, AS_OF) for fact in facts)
    return [fact.value for fact in facts if fact.kind == kind]


def test_no_proceedings_is_checked_zero():
    assert debt_facts((), "ТОВ «ПРИКЛАД»", AS_OF) == (
        Fact(FactKind.ENFORCEMENT_TOTAL, 0, Source.DEBTORS, AS_OF),
    )


def test_counts_by_category_and_publisher_largest_first():
    rows = [
        row("стягнення коштів", "Господарський суд м. Києва", 5),
        row("стягнення коштів на користь держави", "ГУ ДПС у м. Києві", 2),
        row("стягнення коштів на користь держави", "ГУ ПФУ в м. Києві", 4),
        row("стягнення судового збору", "Господарський суд м.Києва", 1),
    ]
    facts = debt_facts(rows, "ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ «ПРИКЛАД»", AS_OF)
    assert values(facts, FactKind.ENFORCEMENT_TOTAL) == [12]
    assert values(facts, FactKind.ENFORCEMENT_BY_CATEGORY) == [
        DebtGroup(DebtCategory.STATE_BUDGET, 6),
        DebtGroup(DebtCategory.OTHER, 5),
        DebtGroup(DebtCategory.COURT_FEE, 1),
    ]
    assert values(facts, FactKind.ENFORCEMENT_BY_PUBLISHER) == [
        DebtGroup(PublisherKind.COURT, 6),
        DebtGroup(PublisherKind.PENSION, 4),
        DebtGroup(PublisherKind.TAX, 2),
    ]
    assert values(facts, FactKind.DEBTOR_NAME_MISMATCH) == []


def test_name_mismatch_uses_most_frequent_debtor_name():
    rows = [
        row("стягнення коштів", "Господарський суд м. Києва", 1, "ТОВ «ПРИКЛАД»"),
        row("стягнення коштів", "Господарський суд м. Києва", 7, "Управління цегельних заводів"),
    ]
    facts = debt_facts(rows, "ТОВ «ПРИКЛАД»", AS_OF)
    assert values(facts, FactKind.DEBTOR_NAME_MISMATCH) == ["Управління цегельних заводів"]


def test_code_missing_in_edr_still_gives_debts_without_name_check():
    rows = [row("стягнення коштів", "Господарський суд м. Києва", 3, "Управління заводів")]
    facts = debt_facts(rows, None, AS_OF)
    assert values(facts, FactKind.ENFORCEMENT_TOTAL) == [3]
    assert values(facts, FactKind.DEBTOR_NAME_MISMATCH) == []


def test_equal_counts_give_same_facts_in_any_row_order():
    # Порядку груп база не гарантує (CI впіймав різний порядок класів із рівною кількістю).
    rows = [
        row("стягнення коштів", "ГУ ДПС у м. Києві", 2, "Управління заводів"),
        row("стягнення коштів", "Господарський суд м. Києва", 2, "Корона-Сервіс"),
    ]
    facts = debt_facts(rows, "ТОВ «ПРИКЛАД»", AS_OF)
    assert debt_facts(rows[::-1], "ТОВ «ПРИКЛАД»", AS_OF) == facts
    assert values(facts, FactKind.ENFORCEMENT_BY_PUBLISHER) == [
        DebtGroup(PublisherKind.COURT, 2),
        DebtGroup(PublisherKind.TAX, 2),
    ]
    assert values(facts, FactKind.DEBTOR_NAME_MISMATCH) == ["Корона-Сервіс"]
