"""Відбиток ПІБ: як людина з реєстру НАЗК зіставляється з людьми ЄДР без збереження імені.

Відбитки людей реєстру пише ingest/nazk.py, відбитки керівників і засновників компанії рахує
перевірка (крок Д6в), тож модуль лежить у db/: обидва шари можуть його імпортувати. Відбиток —
HMAC-SHA256 із секретним ключем RISKUA_PERSON_KEY: md5 імені розгадується перебором ПІБ із того
самого ЄДР, а без ключа — ні (docs/decisions.md, 29.12.2026). Очищення — те, на якому виміряно
точність збігу (docs/sources/nazk.md, «Пошук за людьми»).
"""

from __future__ import annotations

import hashlib
import hmac

# Латинські літери, схожі на кириличні (після upper), стають кириличними; апостроф, записаний
# будь-яким із цих знаків, прибирається: «Мар'яна» і «Марʼяна» — той самий ПІБ.
LOOKALIKES = str.maketrans(
    {**dict(zip("ABCEHIKMOPTXY", "АВСЕНІКМОРТХУ", strict=True)), **dict.fromkeys("'’ʼ`‘")}
)
# Прізвище, ім'я і по батькові: коротший ПІБ (без по батькові, з ініціалами) не зіставляємо.
MIN_NAME_WORDS = 3


def normalize_name(name: str) -> str:
    """ПІБ для порівняння: один пробіл між словами, великі літери, кирилиця, без апострофів."""
    return " ".join(name.split()).upper().translate(LOOKALIKES)


def person_key(secret: bytes, name: str) -> str | None:
    """HMAC-SHA256 очищеного ПІБ (hex); None — у ПІБ менше трьох слів."""
    clean = normalize_name(name)
    if len(clean.split()) < MIN_NAME_WORDS:
        return None
    return hmac.new(secret, clean.encode(), hashlib.sha256).hexdigest()
