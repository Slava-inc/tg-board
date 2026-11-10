"""Локальный запуск API + раздача фронтенда для смоук-проверок.

    python3 tools/dev-server.py [--db /tmp/board.db] [--port 8090]

БД пересоздаётся отдельно: `python3 server/stub/seed.py --db /tmp/board.db`.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "server" / "db"))

from core import app  # noqa: E402
import migrate  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="dev-сервер tg-board")
    parser.add_argument("--db", default="/tmp/board.db")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args(argv)

    # `migrate.connect` регистрирует `regexp`, который используют CHECK-и схемы:
    # голый `sqlite3.connect` валит INSERT-ы с "unknown function: regexp()".
    conn = migrate.connect(args.db, same_thread=False)
    conn.row_factory = sqlite3.Row
    base = f"http://{args.host}:{args.port}"

    # Фото из сида лежат в `media/` (пути в БД — `seed/<id>-<n>.webp`); сервер
    # отдаёт их по префиксу `/seed/`, поэтому `static_root` остаётся на `app/`.
    httpd = app.serve(
        conn,
        host=args.host,
        port=args.port,
        public_base=base,
        allow_anonymous_write=True,
        static_root=ROOT / "app",
        media_root=ROOT / "media",
    )
    print(f"dev-сервер: {base} (static: {ROOT / 'app'})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
