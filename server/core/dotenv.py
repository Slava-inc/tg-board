"""Чтение `.env.local` — общего файла настроек для сервера и бота.

Файл пишет `tools/tunnel-up.sh` (адрес ngrok меняется при каждом запуске), руками
его не правят. Читается без python-dotenv: это несколько строк `KEY=VALUE`, а
зависимость пришлось бы ставить на каждой машине.

Правило приоритета одно для всех процессов: **уже заданная переменная окружения
не перетирается**. Так `BOT_TOKEN=... python3 -m bot.handlers --setup` и разовая
подмена `WEBAPP_URL` на localhost работают без редактирования файла.

Модуль вынесен из `serve.py` в `core`, потому что файл читают оба процесса —
и сервер, и бот. Отдельная копия в каждом гарантировала бы расхождение: именно
так бот остался без `WEBAPP_URL` и падал с `не задан WEBAPP_URL`, хотя адрес в
файле был.
"""
from __future__ import annotations

import os
from pathlib import Path

__all__ = ["parse_env_file", "load_env_file", "ROOT", "ENV_FILE"]

#: Корень проекта: `server/core/dotenv.py` → `server/core` → `server` → корень.
ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env.local"


def parse_env_file(path: Path) -> dict[str, str]:
    """Разобрать файл в словарь. Отсутствующий файл — пустой словарь, не ошибка.

    Комментарии (`#`), пустые строки и строки без `=` пропускаются: файл пишут
    руками, и одна забытая строка не должна ронять запуск. Кавычки снимаются —
    `KEY="значение с пробелами"` читается так же, как без них.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def load_env_file(path: Path | None = None) -> dict[str, str]:
    """Прочитать файл и достроить им `os.environ` (не перетирая заданное).

    Возвращает разобранные значения целиком — их же использует сервер для
    `public_base`, `BOT_TOKEN` и `MODERATORS`.
    """
    values = parse_env_file(path or ENV_FILE)
    for key, value in values.items():
        os.environ.setdefault(key, value)
    return values
