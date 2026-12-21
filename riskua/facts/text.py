"""Тексти з наборів: нормалізація і схожість назв. Спільне для груп у facts/.

Назви й тексти в реєстрах записано по-різному: «м.Києві» і «м. Києві», апостроф чотирма
знаками, латинська i в українських словах, форма власності то повністю, то скорочено.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

APOSTROPHES = str.maketrans({"ʼ": "'", "’": "'", "`": "'"})
# Латинська i серед кириличних літер: «Пенсiйного», «ДПI».
LATIN_I = re.compile(r"(?<=[а-яіїєґ'])i|i(?=[а-яіїєґ])")
CITY = re.compile(r"\bм\.\s*")
SPACES = re.compile(r"\s+")
WORD = re.compile(r"[0-9a-zа-яіїєґ']+")

# Слова форм власності та їх скорочення: «ПАТ» і «ПУБЛІЧНЕ АКЦІОНЕРНЕ ТОВАРИСТВО» — та сама
# компанія, а форма в одному реєстрі буває старою (ВАТ замість ПрАТ). Перелік — за формами
# ЄДР і назвами з боржників та АМКУ (сервер, 21.12.2026).
LEGAL_FORM_WORDS = frozenset(
    {"товариство", "обмеженою", "додатковою", "відповідальністю", "акціонерне", "публічне"}
    | {"приватне", "відкрите", "закрите", "підприємство", "державне", "дочірнє", "комунальне"}
    | {"колективне", "некомерційне"}
    | {"тов", "тзов", "тдв", "тздв", "пат", "прат", "ват", "зат", "ат", "пп", "дп", "кп", "кнп"}
)
# Назви схожі, коли щонайменше половина слів коротшої назви є в довшій (docs/tasks/1.6.md).
MIN_SHARED_WORDS = 0.5
# Слово з опискою («длержавна», «БУДЗАПЕЗПЕЧЕННЯ») — те саме слово, якщо збіг літер від 80 %.
MIN_WORD_SIMILARITY = 0.8
MIN_FUZZY_WORD_LENGTH = 5


def normalize_text(text: str) -> str:
    """Нижній регістр, один апостроф, кирилична і, «м.» -> «міста», одинарні пробіли."""
    text = LATIN_I.sub("і", text.lower().translate(APOSTROPHES))
    return SPACES.sub(" ", CITY.sub("міста ", text)).strip()


def name_words(name: str) -> list[str]:
    """Слова назви без лапок, номерів «№» і форми власності."""
    return [word for word in WORD.findall(normalize_text(name)) if word not in LEGAL_FORM_WORDS]


def same_word(word: str, other: str) -> bool:
    """Те саме слово, зокрема з опискою; короткі слова — лише точний збіг."""
    if word == other:
        return True
    if min(len(word), len(other)) < MIN_FUZZY_WORD_LENGTH:
        return False
    return SequenceMatcher(None, word, other).ratio() >= MIN_WORD_SIMILARITY


def names_differ(name: str, other: str) -> bool:
    """Чи не схожі назви: «можливий збіг» (правила, розділ 4.11), а не доказ.

    Скорочення з перших літер («ЗМЗ» і «Запорізький механічний завод») — схожі. Назва з
    самої форми власності нічого не каже, тож розбіжністю не вважається.
    """
    shorter, longer = sorted((name_words(name), name_words(other)), key=len)
    if not shorter:
        return False
    if len(shorter) == 1 and shorter[0] == "".join(word[0] for word in longer):
        return False
    shared = sum(any(same_word(word, each) for each in longer) for word in shorter)
    return shared / len(shorter) < MIN_SHARED_WORDS
