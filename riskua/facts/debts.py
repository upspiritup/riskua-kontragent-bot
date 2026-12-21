"""Чи є борги: відкриті виконавчі провадження -> факти групи debts.

Що з цього стає сигналом і з якою вагою, вирішують правила (1.7). Тут лише класи: хто видав
виконавчий документ (суд, ДПС, Пенсійний фонд) і категорія стягнення. Шаблони звірено з
назвами й категоріями в реєстрі на сервері (docs/sources/debtors.md, 21.12.2026).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date

from riskua.db.lookup import DebtCountRow
from riskua.domain.models import DebtCategory, DebtGroup, Fact, FactKind, PublisherKind, Source
from riskua.facts.text import names_differ, normalize_text

# Той самий шаблон, що в ingest/debtors.py (звірено в 1.4): модулі одного шару один одного не
# імпортують, тож він повторений, а тест перевіряє, що обидва дають той самий результат.
TAX_PUBLISHER = re.compile(
    r"\b[ОСМ]?(?:ДП[ІI]|ДПА)\b|\b(?:ДПС|ДФС)\b|податк|фіскальн|міндоход", re.IGNORECASE
)
# «ПФУ» і «ПФ» окремим словом, «Пенсійного фонду» й описки в ньому («Пенсійоного»,
# «Пенсйного»): 57 тис. проваджень; хибних збігів серед 40 найчастіших немає.
PENSION_PUBLISHER = re.compile(r"пенсійн|пенс\w*\s+фонд|пфу|\bпф\b")
# «суд», «адмінсуд», «райсуд», «суддя»; ХОАС, ТОАС, ДОАС — окружні адміністративні суди;
# «р/с» — районний суд. «Судно», «судноплавство» — не суд.
COURT_PUBLISHER = re.compile(r"суд(?!н)|\b\w{1,3}оас\b|\bр/с\b")
# Категорія VD_CAT -> клас, перший збіг. Тексти — 51 категорія серед юросіб на сервері.
CATEGORY_PATTERNS = (
    (re.compile(r"на користь держав"), DebtCategory.STATE_BUDGET),
    (re.compile(r"заробітн|трудов"), DebtCategory.WAGES),
    (re.compile(r"судового збору"), DebtCategory.COURT_FEE),
    # Усе, що нараховано самим виконанням: збір, витрати, винагорода й штрафи виконавця.
    (
        re.compile(r"виконавчого (?:збору|провадження)|приватн\w* виконав"),
        DebtCategory.ENFORCEMENT_FEE,
    ),
    (re.compile(r"комунальн"), DebtCategory.UTILITIES),
    (re.compile(r"кредит"), DebtCategory.CREDIT),
    (re.compile(r"стягнення на (?:заставлене )?майно"), DebtCategory.PROPERTY),
    (re.compile(r"адміністративн\w* правопорушен"), DebtCategory.ADMIN_FINE),
)


def publisher_kind(publisher: str | None) -> PublisherKind:
    """Хто видав виконавчий документ. ДПС перевіряється першою, як у журналі 1.4."""
    text = normalize_text(publisher or "")
    if TAX_PUBLISHER.search(text):
        return PublisherKind.TAX
    if PENSION_PUBLISHER.search(text):
        return PublisherKind.PENSION
    if COURT_PUBLISHER.search(text):
        return PublisherKind.COURT
    return PublisherKind.OTHER


def debt_category(category: str | None) -> DebtCategory:
    """Клас категорії стягнення; «стягнення коштів» і решта — OTHER."""
    text = normalize_text(category or "")
    return next(
        (code for pattern, code in CATEGORY_PATTERNS if pattern.search(text)), DebtCategory.OTHER
    )


def largest_first[K: str](counts: Counter[K]) -> list[tuple[K, int]]:
    """Від найбільшого, за рівності — за кодом: порядку груп база не гарантує."""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def debt_facts(rows: Iterable[DebtCountRow], edr_name: str | None, as_of: date) -> tuple[Fact, ...]:
    """Факти групи debts. Немає проваджень — факт enforcement_total = 0: перевірено, боргів немає.

    edr_name — назва з ЄДР; кода немає в ЄДР — None, і назви не порівнюються.
    """
    by_category: Counter[DebtCategory] = Counter()
    by_publisher: Counter[PublisherKind] = Counter()
    names: Counter[str] = Counter()
    for row in rows:
        by_category[debt_category(row.category)] += row.count
        by_publisher[publisher_kind(row.publisher)] += row.count
        if row.debtor_name:
            names[row.debtor_name] += row.count
    facts = [Fact(FactKind.ENFORCEMENT_TOTAL, by_category.total(), Source.DEBTORS, as_of)]
    # Класи — від найбільшого: так їх показує звіт.
    facts += [
        Fact(FactKind.ENFORCEMENT_BY_CATEGORY, DebtGroup(kind, count), Source.DEBTORS, as_of)
        for kind, count in largest_first(by_category)
    ]
    facts += [
        Fact(FactKind.ENFORCEMENT_BY_PUBLISHER, DebtGroup(kind, count), Source.DEBTORS, as_of)
        for kind, count in largest_first(by_publisher)
    ]
    # Коди в реєстрі боржників вносять люди: назва, не схожа на ЄДР, — «можливий збіг».
    debtor_name = largest_first(names)[0][0] if names else None
    if edr_name and debtor_name and names_differ(debtor_name, edr_name):
        facts.append(Fact(FactKind.DEBTOR_NAME_MISMATCH, debtor_name, Source.DEBTORS, as_of))
    return tuple(facts)
