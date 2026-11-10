"""Применение схемы Board Core и служебные задачи (блок `b3`).

Зачем отдельный модуль, если есть `psql -f`. Приёмка b3 требует двух вещей, которых
у `psql` нет: (1) применения **на чистой** БД в этом окружении (PostgreSQL здесь нет,
есть SQLite — см. `dialect.py`) и (2) периодических задач, описанных в DATA-MODEL:
P3 (непривязанные фото старше 24 ч) и хранение событий 7 дней (§1.6).

Использование::

    python3 server/db/migrate.py --sqlite build/board.db   # применить на чистый файл
    python3 server/db/migrate.py --sqlite build/board.db --gc
    python3 server/db/migrate.py --print                   # только показать SQLite-DDL
    python3 server/db/migrate.py --postgres                # psql на $DATABASE_URL

Идемпотентность: `--sqlite` удаляет существующий файл (миграции рассчитаны на чистую
БД, как и в PostgreSQL-варианте), `--gc` можно запускать сколько угодно раз.

`--postgres` вызывает `psql -v ON_ERROR_STOP=1 -f 001_schema.sql` на `$DATABASE_URL` —
это и есть «настоящий» путь; в этом окружении он недоступен (нет `psql`), и скрипт
говорит об этом прямо, а не делает вид, что применил схему.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "001_schema.sql"
SQLITE_SEARCH = HERE / "002_sqlite_search.sql"

# Сроки из DATA-MODEL: P3 — 24 ч на непривязанное фото, §1.6 — 7 дней на события.
UNBOUND_PHOTO_TTL = dt.timedelta(hours=24)
EVENT_RETENTION = dt.timedelta(days=7)

sys.path.insert(0, str(HERE))
from dialect import to_sqlite  # noqa: E402  (путь к модулю добавляется выше)


def sqlite_ddl() -> str:
    """SQLite-DDL, полученный из PostgreSQL-схемы транслятором."""
    return to_sqlite(SCHEMA.read_text(encoding="utf-8"))


def connect(path: str | Path, *, same_thread: bool = True) -> sqlite3.Connection:
    """Соединение с SQLite-БД схемы (с `regexp`, который использует схема).

    Порядок аргументов измерен на 3.45.1, а не угадан: прямой вызов функции в
    `CHECK (regexp(v, '...'))` получает `(значение, шаблон)` — ровно порядок
    PostgreSQL-оператора `~`, ради которого `dialect.py` переводит `x ~ p` в
    `regexp(x, p)`. (У оператора `x REGEXP y` порядок обратный, `(y, x)`; схема этот
    оператор не использует и здесь он намеренно не поддержан.)

    Раньше шим пробовал оба порядка и успевал, если совпал любой, — и это делало
    каждый `CHECK` СЛАБЕЕ PostgreSQL: значение принималось, если сходилось хоть одно
    прочтение. Проверено: `slug = 'a-z'` проходил, потому что шаблон
    `^[a-z0-9-]{1,64}$` в роли строки содержит дефис, который ловит `[a-z]`.
    Теперь прочтение одно и совпадает с `~`.

    `same_thread=False` нужен HTTP-серверу: он обрабатывает запросы в пуле
    потоков и переиспользует одно соединение.
    """

    def regexp(value, pattern) -> int:
        if not isinstance(value, str) or not isinstance(pattern, str):
            return 0
        try:
            return 1 if re.search(pattern, value) else 0
        except re.error:
            # В PostgreSQL невалидный шаблон — ошибка, а не «не совпало». Шаблоны
            # приходят из схемы, поэтому здесь это только страховка от падения.
            return 0

    conn = sqlite3.connect(str(path), check_same_thread=same_thread)
    conn.create_function("regexp", 2, regexp)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def apply_sqlite(path: str | Path, *, fresh: bool = True) -> sqlite3.Connection:
    """Создаёт БД по схеме. `fresh=True` — только на пустой файл (как миграция)."""
    target = Path(path)
    if target.exists():
        if not fresh:
            raise SystemExit(f"{target} уже существует: миграция рассчитана на чистую БД")
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = connect(target)
    conn.executescript(sqlite_ddl())
    conn.executescript(SQLITE_SEARCH.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def apply_postgres(database_url: str) -> None:
    """Применяет исходную схему через `psql` (единственный верный путь для прода)."""
    if shutil.which("psql") is None:
        raise SystemExit(
            "psql не найден: PostgreSQL в этом окружении недоступен. "
            "Для приёмки b3 используйте --sqlite (та же схема через dialect.py)."
        )
    subprocess.run(
        ["psql", database_url, "-v", "ON_ERROR_STOP=1", "-f", str(SCHEMA)],
        check=True,
    )


def _iso(moment: dt.datetime) -> str:
    """ISO-8601 с `Z` — тот же формат, что пишет приложение (см. 001_schema.sql)."""
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def gc(conn: sqlite3.Connection, now: dt.datetime | None = None) -> tuple[int, int]:
    """P3 + хранение событий: удаляет просроченное и возвращает (фото, события).

    `now` передаётся тестами; в работе берётся текущий UTC-момент. Время в схеме —
    ISO-8601 фиксированной ширины, поэтому текстовое сравнение совпадает с
    хронологическим (`<` достаточно, индекс по `created_at`/`ts` используется).
    """
    moment = now or dt.datetime.now(dt.UTC)
    photos = conn.execute(
        "DELETE FROM listing_photos WHERE listing_id IS NULL AND created_at < ?",
        (_iso(moment - UNBOUND_PHOTO_TTL),),
    ).rowcount
    events = conn.execute(
        "DELETE FROM events WHERE ts < ?",
        (_iso(moment - EVENT_RETENTION),),
    ).rowcount
    conn.commit()
    return photos, events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Схема Board Core (b3): применение и обслуживание")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--sqlite", metavar="PATH", help="применить схему на чистый SQLite-файл")
    target.add_argument("--print", action="store_true", help="напечатать SQLite-DDL и выйти")
    target.add_argument("--postgres", action="store_true", help="применить через psql на $DATABASE_URL")
    parser.add_argument("--gc", action="store_true", help="удалить просроченные фото и события")
    args = parser.parse_args(argv)

    if args.print:
        print(sqlite_ddl())
        return 0

    if args.postgres:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise SystemExit("DATABASE_URL не задан")
        apply_postgres(url)
        return 0

    conn = apply_sqlite(args.sqlite)
    if args.gc:
        photos, events = gc(conn)
        print(f"gc: фото {photos}, события {events}")
    tables = conn.execute(
        "select count(*) from sqlite_master where type='table' and name not like 'sqlite_%'"
    ).fetchone()[0]
    print(f"применено: {args.sqlite} ({tables} таблиц)")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
