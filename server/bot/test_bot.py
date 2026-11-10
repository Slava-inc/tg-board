"""Проверка бота `server/bot/bot.py` без Telegram: Bot API подменяется заглушкой.

    python3 -m unittest discover -s server/bot -p 'test_*.py'

Зачем: у бота нет «визуального» выхода, а ошибка в deep-link (`/start listing_<id>`)
проявляется только в чате, руками. Заглушка на `urllib` ловит регрессию сразу:
какие методы вызваны, с какими `web_app.url` и что бот отвечает на команды.

Заглушка — отдельный HTTP-сервер на `127.0.0.1`: `bot.API_ROOT` указывается на
него, поэтому проверяется и разбор ответа (`ok: false`, `description`), а не
только формирование запроса.
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "server"))

from bot import handlers as bot_module  # noqa: E402

WEBAPP = "https://board.example.test/"


class _FakeTelegram(BaseHTTPRequestHandler):
    """Записывает вызовы и отвечает как Bot API."""

    protocol_version = "HTTP/1.1"
    calls: list = []
    fail_methods: set = set()

    def log_message(self, *args) -> None:  # noqa: A003
        pass

    def do_POST(self) -> None:  # noqa: N802
        method = self.path.rsplit("/", 1)[-1]
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append((method, payload))

        if method in type(self).fail_methods:
            body = json.dumps({"ok": False, "description": "Bad Request: chat not found"})
            status = 400
        else:
            result = {"username": "board_bot"} if method == "getMe" else True
            body = json.dumps({"ok": True, "result": result})
            status = 200

        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class BotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeTelegram)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls._saved_root = bot_module.API_ROOT
        bot_module.API_ROOT = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        bot_module.API_ROOT = cls._saved_root
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self) -> None:
        _FakeTelegram.calls = []
        _FakeTelegram.fail_methods = set()
        self.bot = bot_module.Bot("42:TEST", WEBAPP, username="board_bot")

    def sent(self) -> list:
        return [payload for method, payload in _FakeTelegram.calls if method == "sendMessage"]

    def webapp_urls(self, payload: dict) -> list:
        markup = payload.get("reply_markup") or {}
        return [b.get("web_app", {}).get("url")
                for row in markup.get("inline_keyboard", []) for b in row]

    def test_setup_sets_menu_and_commands(self) -> None:
        self.bot.setup()
        methods = [m for m, _ in _FakeTelegram.calls]
        self.assertEqual(methods, ["getMe", "setChatMenuButton", "setMyCommands"])

        menu = dict(_FakeTelegram.calls)["setChatMenuButton"]["menu_button"]
        self.assertEqual(menu["type"], "web_app")
        # Косая черта на конце обязательна: без неё `#new` в `/new` разрешился бы
        # от корня домена, а не от приложения.
        self.assertEqual(menu["web_app"]["url"], WEBAPP)

        commands = [c["command"] for c in
                    dict(_FakeTelegram.calls)["setMyCommands"]["commands"]]
        self.assertEqual(commands, ["start", "new", "help"])

    def test_trailing_slash_is_added_once(self) -> None:
        bot = bot_module.Bot("42:TEST", "https://board.example.test")
        self.assertEqual(bot.webapp_url, WEBAPP)

    def test_empty_token_is_rejected(self) -> None:
        with self.assertRaises(bot_module.TelegramError):
            bot_module.Bot("", WEBAPP)

    def test_relative_webapp_url_is_rejected(self) -> None:
        with self.assertRaises(bot_module.TelegramError):
            bot_module.Bot("42:TEST", "/app/")

    # ── команды ──────────────────────────────────────────────────────────
    def _message(self, text: str, chat_id: int = 777) -> dict:
        return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}

    def test_start_opens_the_board(self) -> None:
        self.bot.handle(self._message("/start"))
        payloads = self.sent()
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["chat_id"], 777)
        self.assertEqual(self.webapp_urls(payloads[0]), [WEBAPP])

    def test_start_with_listing_deep_link_opens_the_listing(self) -> None:
        # Формат `listing_<id>` — не наше изобретение: ровно его возвращает
        # `contact_seller` в `tgUrl` (server/core/app.py), и ссылка из чата
        # продавцу обязана приводить в карточку, а не на ленту.
        self.bot.handle(self._message("/start listing_01J8ZK4Q2M"))
        payloads = self.sent()
        self.assertEqual(self.webapp_urls(payloads[0]),
                         [f"{WEBAPP}listing/01J8ZK4Q2M"])

    def test_start_with_empty_payload_falls_back_to_board(self) -> None:
        self.bot.handle(self._message("/start listing_"))
        self.assertEqual(self.webapp_urls(self.sent()[0]), [WEBAPP])

    def test_commands_are_matched_with_bot_suffix(self) -> None:
        # В группах Telegram присылает `/start@board_bot`: команду без отсечения
        # суффикса бот не узнал бы, и в чате был бы ответ по умолчанию.
        self.bot.handle(self._message("/new@board_bot"))
        self.assertEqual(self.webapp_urls(self.sent()[0]), [f"{WEBAPP}#new"])

    def test_new_opens_the_form(self) -> None:
        self.bot.handle(self._message("/new"))
        self.assertEqual(self.webapp_urls(self.sent()[0]), [f"{WEBAPP}#new"])

    def test_help_answers_with_rules(self) -> None:
        self.bot.handle(self._message("/help"))
        text = self.sent()[0]["text"]
        self.assertIn("«Мои»", text)
        self.assertEqual(self.webapp_urls(self.sent()[0]), [WEBAPP])

    def test_plain_text_gets_the_welcome(self) -> None:
        self.bot.handle(self._message("привет"))
        self.assertEqual(self.webapp_urls(self.sent()[0]), [WEBAPP])

    def test_update_without_chat_is_ignored(self) -> None:
        # Правки сообщений и `my_chat_member` не должны ронять обработчик.
        self.bot.handle({"update_id": 2, "edited_message": {"text": "x"}})
        self.assertEqual(self.sent(), [])

    def test_error_from_bot_api_raises_with_description(self) -> None:
        # Сообщение Bot API попадает в текст ошибки: иначе отладка «chat not
        # found» превращается в угадывание по коду 400.
        _FakeTelegram.fail_methods = {"sendMessage"}
        with self.assertRaises(bot_module.TelegramError) as ctx:
            self.bot.handle(self._message("/start"))
        self.assertIn("chat not found", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
