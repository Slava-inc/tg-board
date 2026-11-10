"""Боевой запуск Board Core: API + TMA-статика под HTTPS-туннелем.

    BOT_TOKEN=... BOT_USERNAME=... python3 server/serve.py --port 8090 \
        --origins https://<домен>.ngrok-free.app

Чем отличается от `tools/dev-server.py` (и почему одного стенда недостаточно):

* **анонимной записи нет.** На стенде `allow_anonymous_write=True`, и это делает
  модератором любого (`core/app.py`, `_require_moderator`). В Telegram такой
  флаг означал бы, что очередь проверки разбирает каждый пользователь;
* **origin мини-приложения задаётся явно.** Telegram открывает страницу с
  публичного домена, а `DEFAULT_ORIGINS` знает только `127.0.0.1:8090` — без
  `--origins` браузер отверг бы запросы мини-аппа к API по CORS;
* **`public_base` = публичный HTTPS-адрес.** Он попадает в `url` карточки и в
  ссылки `tgUrl`; ссылка `http://127.0.0.1` из чата Telegram недоступна.

Подпись `initData` этот запуск ещё не проверяет — это отдельный шаг (`b5`).
Пока он не сделан, сервер **отвергает запись без `initData`** (401), но не
различает пользователей: автор определяется `App.current_user()`. Поэтому
режим годится для проверки сценариев в Telegram, а не для приёма реальных
пользователей — об этом предупреждает строка в логе на старте.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "server" / "db"))

from core import app  # noqa: E402
from core.dotenv import parse_env_file  # noqa: E402
import migrate  # noqa: E402


def _origins(raw: str | None, public_base: str) -> list[str]:
    """Список разрешённых origin: явные из `--origins` плюс сам `public_base`.

    `public_base` добавляется всегда: страница и API живут на одном домене, и
    забыть его в списке — значит получить отказ CORS на ровном месте.
    """
    items = [o.strip().rstrip("/") for o in (raw or "").split(",") if o.strip()]
    if public_base not in items:
        items.append(public_base)
    return items


def _env_local(path: Path) -> dict:
    """Значения из `.env.local` (`KEY=VALUE`). Файл пишет `tools/tunnel-up.sh`.

    Само чтение живёт в `core.dotenv` — тот же файл читает бот, и одна
    реализация на два процесса исключает расхождение.
    """
    return parse_env_file(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Board Core + TMA (режим Telegram)")
    parser.add_argument("--db", default=os.environ.get("DB_PATH", "/tmp/board.db"))
    parser.add_argument("--host", default="127.0.0.1",
                        help="слушать локально: наружу отдаёт туннель или nginx")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--public-base", default=os.environ.get("WEBAPP_URL"),
                        help="публичный HTTPS-адрес мини-приложения (без / в конце); "
                             "если не задан — берётся WEBAPP_URL из .env.local")
    parser.add_argument("--origins", default=os.environ.get("ALLOWED_ORIGINS"),
                        help="через запятую; добавится и --public-base")
    parser.add_argument("--env-file", default=str(ROOT / ".env.local"),
                        help="откуда брать WEBAPP_URL/BOT_TOKEN (пишет tools/tunnel-up.sh)")
    parser.add_argument("--static-root", default=str(ROOT / "app"))
    parser.add_argument("--media-root", default=os.environ.get("MEDIA_ROOT",
                                                               str(ROOT / "media")))
    parser.add_argument("--allow-anonymous-write", action="store_true",
                        help="как на стенде: анонимная запись и модератор без входа")
    args = parser.parse_args(argv)

    env = _env_local(Path(args.env_file))
    # `public_base` — не косметика: он попадает в `url` карточки и в ссылки
    # `tgUrl`. С `127.0.0.1` объявление, созданное из Telegram, открывалось бы
    # у пользователя в пустоту, поэтому адрес туннеля подхватывается сам.
    public_base = (args.public_base or env.get("WEBAPP_URL")
                   or f"http://{args.host}:{args.port}").rstrip("/")
    if not public_base.startswith("https://"):
        # Не отказ: локальная проверка через http нужна чаще, чем кажется.
        # Но молчать нельзя — Telegram мини-апп по http не откроет.
        print("ВНИМАНИЕ: public_base не HTTPS — Telegram Mini App такой адрес не откроет.",
              file=sys.stderr)

    # `migrate.connect` регистрирует `regexp`, который используют CHECK-и схемы:
    # голый `sqlite3.connect` валит INSERT-ы с "unknown function: regexp()".
    conn = migrate.connect(args.db, same_thread=False)
    conn.row_factory = sqlite3.Row

    httpd = app.serve(
        conn,
        host=args.host,
        port=args.port,
        public_base=public_base,
        allow_anonymous_write=args.allow_anonymous_write,
        static_root=Path(args.static_root),
        media_root=Path(args.media_root),
        allowed_origins=_origins(args.origins, public_base),
    )

    print(f"Board Core: {public_base} (слушает {args.host}:{args.port})", flush=True)
    print(f"  статика: {args.static_root}; медиа: {args.media_root}", flush=True)
    print(f"  БД: {args.db}; origin: {', '.join(_origins(args.origins, public_base))}",
          flush=True)
    if args.allow_anonymous_write:
        print("  ВНИМАНИЕ: --allow-anonymous-write — модератор без входа (только стенд!)",
              flush=True)
    else:
        print("  вход: заголовок Authorization: Bearer <initData>; подпись пока не "
              "проверяется (b5), все записи идут от одного пользователя", flush=True)
    # Без токена бот не настраивается (`python3 -m bot.handlers`), а без
    # `MODERATORS` очередь проверки не разберёт никто — проверить это глазами в
    # логе дешевле, чем искать причину «ничего не работает» в чате.
    if not (os.environ.get("BOT_TOKEN") or env.get("BOT_TOKEN")):
        print("  ВНИМАНИЕ: BOT_TOKEN не задан — бот не сможет настроить меню и "
              "обработать /start (это отдельный процесс, см. admin/ADMIN.md)",
              file=sys.stderr)
    if not os.environ.get("MODERATORS"):
        print("  ВНИМАНИЕ: MODERATORS не задан — очередь модерации недоступна никому",
              file=sys.stderr)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("остановлено", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
