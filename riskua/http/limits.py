"""Мережеві ліміти, таймаути й повтори: одна таблиця на весь проєкт.

Цифри — з docs/project-rules.md, розділ 5. check.py їх не бачить, тож збіг із правилами
звіряє рецензент, а тест tests/http/test_limits.py не дає змінити їх непомітно.
"""

from __future__ import annotations

from dataclasses import dataclass

# Таймаути, секунди. Таймаут читання — пауза між порціями даних, а не час усієї відповіді:
# великий набір вантажиться хвилинами, але сервер не мовчить довше за хвилину.
CONNECT_TIMEOUT = 5.0
LIVE_READ_TIMEOUT = 15.0
DOWNLOAD_READ_TIMEOUT = 60.0
# Повільне джерело довго готує відповідь, перш ніж надіслати перший байт: реєстр НАЗК —
# ≈ 200 с. Лише для набору, який його просить (docs/decisions.md, 29.12.2026).
SLOW_DOWNLOAD_READ_TIMEOUT = 600.0

# Повтори лише для GET і лише на 429, 5xx і мережеві помилки: паузи плюс випадкові
# 0–0,5 с, щоб кілька процесів не стукали в сервер одночасно.
RETRY_DELAYS = (1.0, 2.0, 4.0)
RETRY_JITTER = 0.5
# Сервер просить зачекати довше — вважаємо джерело недоступним, а не чекаємо.
RETRY_AFTER_LIMIT = 60.0

# Запобіжник: стільки помилок поспіль вимикають хост на стільки секунд.
BREAKER_FAILURES = 5
BREAKER_COOLDOWN = 600.0

# Живу відповідь, більшу за це, не дочитуємо: сторінка сайту чи відповідь API такою не буває,
# а пам'ять бота спільна для всіх перевірок. Набори вантажаться у файл і цієї межі не мають.
LIVE_MAX_BYTES = 10 * 1024 * 1024
# Порція, якою набір пишеться на диск: у пам'яті одночасно лише вона.
DOWNLOAD_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class HostLimit:
    """Скільки запитів до хоста одночасно і скільки за секунду."""

    concurrent: int
    per_second: float


# Хост, якого немає в таблиці: найобережніший ліміт.
DEFAULT_LIMIT = HostLimit(concurrent=1, per_second=1.0)

HOST_LIMITS: dict[str, HostLimit] = {
    # Prozorro: публічний API і пошук порталу.
    "public.api.openprocurement.org": HostLimit(concurrent=2, per_second=3.0),
    "prozorro.gov.ua": HostLimit(concurrent=2, per_second=3.0),
}


def limit_for(host: str) -> HostLimit:
    """Ліміт хоста з таблиці; для невідомого — DEFAULT_LIMIT."""
    return HOST_LIMITS.get(host.lower(), DEFAULT_LIMIT)
