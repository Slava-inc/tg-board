"""Бот доски объявлений: точка входа в мини-приложение и deep-link на объявление.

    python3 -m bot.handlers                  # long polling (запуск из `server/`)
    python3 -m bot.handlers --setup          # только меню/команды, без опроса
    python3 -m bot.handlers --once           # обработать накопившиеся и выйти

Настройки берутся из `.env.local` в корне проекта (`BOT_TOKEN`, `BOT_USERNAME`,
`WEBAPP_URL`); файл пишет `tools/tunnel-up.sh`. Переменная окружения с тем же
именем важнее файла, поэтому разовая подмена работает без правки файла:

    WEBAPP_URL=http://127.0.0.1:8090 python3 -m bot.handlers --setup

Модуль называется `handlers`, а не `bot`: пакет `bot` и модуль `bot.bot`
неразличимы при импорте (`from bot import bot` приводит к самому пакету).

Почему `urllib`, а не aiogram: в окружении нет сторонних зависимостей, а боту нужно
ровно три вещи — `getUpdates`, `sendMessage` и настройка меню. Как только появится
вебхук и проверка подписи (`b5`), модуль заменяется целиком; команды остаются те же.

Границы, которые соблюдаются здесь:

* **бот не читает БД.** Данные идут только через HTTP API Board Core
  (`WEBAPP_URL`): иначе появилась бы вторая проекция карточки, и она разошлась бы
  с контрактом `server/openapi.yaml`;
* **`initData` не логируется.** Он приходит только в мини-приложении, но правило
  «ничего из авторизации в лог» держится и в боте (R1 плана);
* **deep-link `listing_<id>`** — ровно тот формат, что отдаёт сервер в
  `contact_seller` (`t.me/<бот>?start=listing_<id>`); бот обязан его понимать,
  иначе кнопка «Написать продавцу» ведёт в пустоту.

| Команда | Что делает |
|---|---|
| `/start` | приветствие + кнопка «Открыть доску» (мини-приложение) |
| `/start listing_<id>` | карточка объявления + кнопка «Открыть объявление» |
| `/new` | открывает мини-приложение на форме подачи |
| `/help` | что умеет бот и где посмотреть правила |
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# `core.dotenv` лежит рядом (`server/`), но при запуске `python3 -m bot.handlers`
# из `server/` путь и так есть; добавляем явно, чтобы модуль работал и при
# вызове из другого каталога (`python3 server/bot/handlers.py`).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.dotenv import load_env_file  # noqa: E402

API_ROOT = "https://api.telegram.org"
DEFAULT_TIMEOUT = 30


class TelegramError(RuntimeError):
    """Ошибка Bot API: отдельный класс, чтобы `main` не путал её с сетевым сбоем."""


class Bot:
    def __init__(self, token: str, webapp_url: str, *, username: str = "",
                 timeout: int = DEFAULT_TIMEOUT) -> None:
        if not token:
            raise TelegramError("не задан BOT_TOKEN")
        if not webapp_url.startswith(("https://", "http://")):
            raise TelegramError(f"WEBAPP_URL должен быть абсолютным URL: {webapp_url!r}")
        self.token = token
        self.webapp_url = webapp_url.rstrip("/") + "/"
        self.username = username or os.environ.get("BOT_USERNAME", "")
        self.timeout = timeout

    # ── транспорт ────────────────────────────────────────────────────────
    def call(self, method: str, payload: dict | None = None) -> dict:
        url = f"{API_ROOT}/bot{self.token}/{method}"
        request = urllib.request.Request(
            url, data=json.dumps(payload or {}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            # Bot API отдаёт человекочитаемое `description`; без него отладка бота
            # сводится к угадыванию по коду 400.
            detail = exc.read().decode("utf-8", "replace")
            raise TelegramError(f"{method}: HTTP {exc.code} {detail}") from None
        except urllib.error.URLError as exc:
            raise TelegramError(f"{method}: сеть недоступна ({exc.reason})") from None
        if not body.get("ok"):
            raise TelegramError(f"{method}: {body.get('description')}")
        return body.get("result")

    # ── настройка ────────────────────────────────────────────────────────
    def setup(self) -> None:
        """Меню и команды: без меню TMA не открыть из чата."""
        me = self.call("getMe") or {}
        self.username = me.get("username") or self.username
        self.call("setChatMenuButton", {
            "menu_button": {
                "type": "web_app",
                "text": "Доска",
                "web_app": {"url": self.webapp_url},
            }
        })
        self.call("setMyCommands", {"commands": [
            {"command": "start", "description": "Открыть доску объявлений"},
            {"command": "new", "description": "Разместить объявление"},
            {"command": "help", "description": "Как это работает"},
        ]})
        print(f"бот настроен: @{self.username} → {self.webapp_url}", flush=True)

    # ── обработчики ──────────────────────────────────────────────────────
    def handle(self, update: dict) -> None:
        message = update.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if not chat_id:
            return  # правки сообщений и прочие типы — не наши
        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            self._welcome(chat_id)
            return

        command, _, argument = text[1:].partition(" ")
        command = command.split("@", 1)[0].lower()  # `/start@board_bot` в группах
        argument = argument.strip()

        if command == "start" and argument.startswith("listing_"):
            self._share_listing(chat_id, argument[len("listing_"):].strip())
        elif command == "new":
            self._new_listing(chat_id)
        elif command == "help":
            self._help(chat_id)
        else:
            self._welcome(chat_id)

    def _webapp_keyboard(self, text: str, path: str = "") -> dict:
        return {"inline_keyboard": [[{"text": text, "web_app": {
            "url": f"{self.webapp_url}{path}"}}]]}

    def _welcome(self, chat_id: int) -> None:
        self.call("sendMessage", {
            "chat_id": chat_id,
            "text": "Доска объявлений: покупайте и продавайте рядом.\n\n"
                    "Подача занимает три шага, объявление проходит проверку.",
            "reply_markup": self._webapp_keyboard("Открыть доску"),
            "disable_web_page_preview": True,
        })

    def _new_listing(self, chat_id: int) -> None:
        self.call("sendMessage", {
            "chat_id": chat_id,
            "text": "Новое объявление: фото, цена, описание и контакты.",
            "reply_markup": self._webapp_keyboard("Разместить", "#new"),
        })

    def _help(self, chat_id: int) -> None:
        self.call("sendMessage", {
            "chat_id": chat_id,
            "text": "Как это работает:\n"
                    "• «Открыть доску» — вся лента объявлений.\n"
                    "• «Разместить» — три шага: что и где, цена и описание, контакты.\n"
                    "• Своё объявление можно изменить или снять — раздел «Мои».\n"
                    "• Связь с продавцом — только внутри Telegram, номер в чат "
                    "не попадает.",
            "reply_markup": self._webapp_keyboard("Открыть доску"),
            "disable_web_page_preview": True,
        })

    def _share_listing(self, chat_id: int, listing_id: str) -> None:
        """`/start listing_<id>` — переход по ссылке из «Написать продавцу»."""
        if not listing_id:
            self._welcome(chat_id)
            return
        self.call("sendMessage", {
            "chat_id": chat_id,
            "text": "Вот объявление, о котором вы спрашивали. Откройте его в "
                    "приложении, чтобы написать продавцу.",
            "reply_markup": {"inline_keyboard": [[{
                "text": "Открыть объявление",
                "web_app": {"url": f"{self.webapp_url}listing/{listing_id}"},
            }]]},
            "disable_web_page_preview": True,
        })

    # ── цикл ─────────────────────────────────────────────────────────────
    def run(self, *, once: bool = False) -> None:
        offset = 0
        failures = 0
        while True:
            try:
                updates = self.call("getUpdates", {
                    "offset": offset, "timeout": 25,
                    "allowed_updates": ["message"],
                }) or []
            except TelegramError as exc:
                # Сеть и 5xx — ждём и повторяем: падать на каждом обрыве нельзя,
                # иначе бот «умирает» молча, и перезапускает его только человек.
                # Пауза растёт до 30 с: на плохом канале `timed out` идёт сериями,
                # и цикл «упал — через 3 с снова» держит соединение занятым,
                # из-за чего следующий опрос обрывается так же.
                failures += 1
                pause = min(3 * failures, 30)
                print(f"опрос не удался: {exc}; повтор через {pause} с", file=sys.stderr,
                      flush=True)
                time.sleep(pause)
                continue
            failures = 0
            for update in updates:
                offset = max(offset, update.get("update_id", 0) + 1)
                try:
                    self.handle(update)
                except TelegramError as exc:
                    print(f"обновление не обработано: {exc}", file=sys.stderr, flush=True)
            if once:
                return


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="бот tg-board")
    parser.add_argument("--setup", action="store_true",
                        help="только настроить меню и команды, без опроса")
    parser.add_argument("--once", action="store_true",
                        help="обработать накопившиеся обновления и выйти")
    parser.add_argument("--env-file", default=None,
                        help="откуда брать BOT_TOKEN/WEBAPP_URL "
                             "(по умолчанию .env.local в корне проекта)")
    args = parser.parse_args(argv)

    # Настройки живут в одном `.env.local` (его пишет `tools/tunnel-up.sh`):
    # без этого бот запускался только с переменными, заданными вручную, и падал
    # с `не задан WEBAPP_URL`, хотя адрес в файле был. Уже заданные переменные
    # окружения приоритетнее файла — разовая подмена не требует правки файла.
    load_env_file(Path(args.env_file) if args.env_file else None)

    # `API_ROOT` подменяется переменной окружения: у Bot API иного контура
    # (тестовый сервер, локальный Bot API) другой хост, и угадывать его по
    # префиксу токена — хрупко.
    global API_ROOT
    API_ROOT = os.environ.get("TELEGRAM_API_ROOT", API_ROOT).rstrip("/")

    token = os.environ.get("BOT_TOKEN", "").strip()
    webapp_url = os.environ.get("WEBAPP_URL", "").strip()
    if not webapp_url:
        parser.error("не задан WEBAPP_URL — публичный HTTPS-адрес мини-приложения. "
                     "Он должен быть в .env.local (его пишет "
                     "`sh tools/tunnel-up.sh start`) или в окружении.")

    try:
        bot = Bot(token, webapp_url, username=os.environ.get("BOT_USERNAME", ""))
        bot.setup()
        if not args.setup:
            print("опрос обновлений запущен (Ctrl+C — остановить)", flush=True)
            bot.run(once=args.once)
    except TelegramError as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("остановлено", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
