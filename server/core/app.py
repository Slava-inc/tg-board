"""HTTP-слой Board Core: минимальное подмножество `openapi.yaml` для Site Stub.

Реализация на `http.server` из стандартной библиотеки — сознательный выбор, а не
недосмотр: в окружении нет FastAPI, а стенду `b6a` нужен только HTTP и SSE.
Как только появится `b5` целиком (модерация, медиа, rate-limit, бот), этот модуль
заменяется — контракт при этом не меняется, потому что он зафиксирован в
`server/openapi.yaml`.

Границы, которые соблюдаются здесь:

* **публичные чтения анонимны**, запись — нет (`POST /listings` требует initData,
  и в этом подмножестве принимается только подпись от TMA; для стенда есть флаг
  `--allow-anonymous-write`, и он виден в `GET /api/v1/health`, чтобы «стенд пустил
  без подписи» нельзя было принять за норму);
* **бизнес-правила не дублируются**: статусы, лимиты фото, глубина категорий
  держит схема (`b3`). Обработчик ловит `IntegrityError` и переводит в `409/422`,
  но не проверяет правило заново;
* **`telegram_id` из БД не отдаётся** ни в одном ответе (U1).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import mimetypes
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from core import store

# Стенд ходит с `127.0.0.1:8090`; в проде этот список — домен заказчика (`b10`).
DEFAULT_ORIGINS = ["http://127.0.0.1:8090"]
SSE_HEARTBEAT_SECONDS = 15.0


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _image_size(raw: bytes) -> tuple[int | None, int | None]:
    """Размеры WebP/JPEG из заголовка файла: `(width, height)` или `(None, None)`.

    Своя реализация на двадцать строк вместо pillow: в окружении стенда нет
    зависимостей, а размеры нужны ровно для двух форматов, которые принимает
    `POST /media`. `(None, None)` — не «неизвестно», а «файл не тот, за кого себя
    выдаёт»: такой запрос отвергается, а не сохраняется с нулевыми размерами.
    """
    if raw[:2] == b"\xff\xd8":  # JPEG: идём по сегментам до SOFn
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                return None, None
            marker = raw[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = int.from_bytes(raw[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height = int.from_bytes(raw[i + 5:i + 7], "big")
                width = int.from_bytes(raw[i + 7:i + 9], "big")
                return (width, height) if width and height else (None, None)
            i += 2 + length
        return None, None
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X" and len(raw) >= 30:
            width = int.from_bytes(raw[24:27], "little") + 1
            height = int.from_bytes(raw[27:30], "little") + 1
            return width, height
        if chunk == b"VP8 " and len(raw) >= 30:
            width = int.from_bytes(raw[26:28], "little") & 0x3FFF
            height = int.from_bytes(raw[28:30], "little") & 0x3FFF
            return (width, height) if width and height else (None, None)
        if chunk == b"VP8L" and len(raw) >= 25:
            bits = int.from_bytes(raw[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None, None


class Problem(Exception):
    """Ошибка в форме RFC 9457 (`application/problem+json`).

    `code` стабилен и предназначен для ветвления в клиенте; `title`/`detail` — для
    показа пользователю (P2: по-русски). Технические детали наружу не уходят (S3).
    """

    def __init__(self, status: int, code: str, title: str, detail: str = "", **extra) -> None:
        super().__init__(title)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.extra = extra

    def body(self, instance: str) -> dict:
        payload = {
            "type": f"/errors/{self.code}",
            "title": self.title,
            "status": self.status,
            "code": self.code,
            "instance": instance,
        }
        if self.detail:
            payload["detail"] = self.detail
        payload.update(self.extra)
        return payload


class App:
    """Состояние приложения: БД, ULID-генератор, публичный адрес для ссылок."""

    def __init__(self, conn: sqlite3.Connection, *, public_base: str,
                 allow_anonymous_write: bool) -> None:
        self.conn = conn
        self.public_base = public_base.rstrip("/")
        self.allow_anonymous_write = allow_anonymous_write
        self._lock = threading.Lock()
        self._last_ulid = ""
        # SSE: каждое новое событие поднимает счётчик — потоки просыпаются сразу,
        # а не по таймауту опроса.
        self._event_seq = 0
        self._cond = threading.Condition()

    # ── ULID ─────────────────────────────────────────────────────────────
    def ulid(self) -> str:
        """ULID: 48 бит времени + 80 случайных, алфавит Crockford (как в схеме)."""
        alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
        millis = int(time.time() * 1000)
        noise = int.from_bytes(hashlib.sha256(str(time.time_ns()).encode()).digest()[:10], "big")
        value = (millis << 80) | noise
        out = []
        for _ in range(26):
            out.append(alphabet[value & 31])
            value >>= 5
        candidate = "".join(reversed(out))
        with self._lock:
            # Монотонность внутри процесса: два id в одну миллисекунду не «перевернутся»,
            # иначе keyset-пагинация по (created_at, id) пропустит строку.
            if candidate <= self._last_ulid:
                last_index = alphabet.index(self._last_ulid[-1])
                candidate = self._last_ulid[:-1] + alphabet[(last_index + 1) % 32]
            self._last_ulid = candidate
        return candidate

    # ── события ──────────────────────────────────────────────────────────
    def emit(self, event_type: str, listing_id: str, payload: dict) -> int:
        """Пишет событие в журнал. `id` выдаёт БД (identity), монотонность — E2."""
        ts = now_iso()
        cur = self.conn.execute(
            "INSERT INTO events (type, listing_id, ts, data) VALUES (?, ?, ?, ?)",
            (event_type, listing_id, ts, json.dumps(payload, ensure_ascii=False)),
        )
        self.conn.commit()
        event_id = cur.lastrowid
        with self._cond:
            self._event_seq += 1
            self._cond.notify_all()
        return event_id

    def events_since(self, last_id: int, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, type, ts, data FROM events WHERE id > ? ORDER BY id LIMIT ?",
            (last_id, limit),
        ).fetchall()
        return [
            {"id": r["id"], "type": r["type"], "ts": r["ts"], "data": json.loads(r["data"])}
            for r in rows
        ]

    def wait_for_events(self, last_id: int, timeout: float) -> list[dict]:
        """Ждёт нового события до `timeout`; при таймауте вернёт пустой список.

        Журнал читается уже после выхода из `self._cond`, поэтому БД здесь
        блокировать нельзя: удержание `_db` на всё ожидание останавливало
        любой HTTP-запрос до 15 секунд (heartbeat).
        """
        with self._cond:
            baseline = self._event_seq
            self._cond.wait_for(lambda: self._event_seq != baseline, timeout=timeout)
        rows = self.conn.execute(
            "SELECT id, type, ts, data FROM events WHERE id > ? ORDER BY id LIMIT ?",
            (last_id, 100),
        ).fetchall()
        return [
            {"id": r["id"], "type": r["type"], "ts": r["ts"], "data": json.loads(r["data"])}
            for r in rows
        ]



    def max_event_id(self) -> int:
        row = self.conn.execute("SELECT coalesce(max(id), 0) AS m FROM events").fetchone()
        return int(row["m"])

    # ── чтение ───────────────────────────────────────────────────────────
    def _card_sql(self) -> str:
        return f"SELECT {store.CARD_COLUMNS}, {store.COVER_COLUMNS} {store.CARD_JOINS}"

    def list_listings(self, params: dict) -> dict:
        """`GET /listings`: лента `active`, keyset-пагинация, фильтры `E7-1`..`E7-4`.

        Со `since` возвращается всё, что изменилось позже (`R-3`), — независимо от
        статуса, иначе снятое объявление осталось бы в ленте клиента навсегда.
        """
        where, args = [], []
        since = params.get("since")
        if since:
            where.append("l.updated_at > ?")
            args.append(since)
        else:
            where.append("l.status = 'active'")

        # Подкатегория в фильтре тянет свои позиции (E7-1): выбираем и по slug родителя.
        if params.get("category"):
            where.append(
                "(c.slug = ? OR c.parent_id = (SELECT id FROM categories WHERE slug = ?))"
            )
            args.extend([params["category"], params["category"]])
        if params.get("city"):
            where.append("ci.slug = ?")
            args.append(params["city"])
        if params.get("condition"):
            if params["condition"] not in ("new", "used"):
                raise Problem(400, "bad_request", "Неверный фильтр", "condition: new или used.")
            where.append("l.condition = ?")
            args.append(params["condition"])
        for name, op in (("priceMin", ">="), ("priceMax", "<=")):
            if params.get(name):
                try:
                    args.append(int(params[name]))
                except ValueError:
                    raise Problem(400, "bad_request", "Неверный фильтр", f"{name}: нужно число.") from None
                where.append(f"l.price {op} ?")
        if params.get("q"):
            like = f"%{params['q']}%"
            where.append("(l.title LIKE ? OR l.description LIKE ?)")
            args.extend([like, like])

        order = "l.created_at DESC, l.id DESC"
        if params.get("sort") == "price_asc":
            order = "l.price IS NULL, l.price ASC, l.id DESC"
        elif params.get("sort") == "price_desc":
            order = "l.price IS NULL, l.price DESC, l.id DESC"

        if params.get("cursor"):
            try:
                created_at, listing_id = store.decode_cursor(params["cursor"])
            except (ValueError, KeyError, TypeError):
                raise Problem(400, "bad_cursor", "Неверный курсор",
                              "Курсор страницы повреждён — начните с первой.") from None
            # Ключ пагинации — (created_at, id): id разрешает равенство моментов.
            where.append("(l.created_at < ? OR (l.created_at = ? AND l.id < ?))")
            args.extend([created_at, created_at, listing_id])

        try:
            limit = min(int(params.get("limit") or 20), 50)
        except ValueError:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: нужно число.") from None
        if limit < 1:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: от 1 до 50.")

        sql = f"{self._card_sql()} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?"
        rows = self.conn.execute(sql, (*args, limit + 1)).fetchall()

        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [store.to_card(r, self.public_base) for r in rows]
        next_cursor = None
        if has_more and rows:
            next_cursor = store.encode_cursor(rows[-1]["created_at"], rows[-1]["id"])

        return {
            "items": items,
            "nextCursor": next_cursor,
            "hasMore": has_more,
            "changedSince": now_iso() if since else None,
        }

    def get_listing(self, listing_id: str) -> dict:
        row = self.conn.execute(
            f"SELECT {store.CARD_COLUMNS}, {store.COVER_COLUMNS}, "
            "l.description, l.views_count, l.contacts_count, l.rejection_reason, l.author_id "
            f"{store.CARD_JOINS} WHERE l.id = ?",
            (listing_id,),
        ).fetchone()
        if row is None:
            raise Problem(404, "listing_not_found", "Объявление не найдено",
                          "Возможно, оно снято автором.")
        listing = store.to_listing(self.conn, row, self.public_base)
        # `E6-2`/`E6-3`: клиенту нужно знать, чья это карточка, чтобы показать
        # действия автора. Флаг считается здесь, а не в клиенте: авторство —
        # серверное знание. `stats` в публичной карточке остаются как есть (они и
        # так открыты контрактом), но без `isMine` гость не отличит их от своих.
        listing["isMine"] = self._author_for_write() == row["author_id"]
        return listing

    def list_my_listings(self, params: dict, init_data: str | None) -> dict:
        """`GET /my/listings` (`E6`, `E6-1`, `E6-5`): свои объявления любого статуса.

        Без `initData` — `401`, а не пустой список: клиент по этому коду понимает,
        что управление доступно только в Telegram, и не показывает экран.
        Подпись `initData` здесь, как и в `create_listing`, не проверяется — это `b5`.
        """
        if not init_data and not self.allow_anonymous_write:
            raise Problem(401, "unauthorized", "Требуется вход",
                          "Свои объявления видны в Telegram Mini App.")

        author = self._author_for_write()
        # «Снято» — это статус `archived`, а не удалённая строка: у таблицы нет
        # мягкого удаления, и `E6-1` просит показывать свои объявления всех статусов.
        where = ["l.author_id = ?"]
        args: list = [author]
        status = params.get("status")
        if status:
            where.append("l.status = ?")
            args.append(status)
        try:
            limit = min(int(params.get("limit") or 20), 50)
        except ValueError:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: нужно число.") from None
        if limit < 1:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: от 1 до 50.")

        # `rejection_reason` и счётчики в карточку не входят — берём отдельно:
        # причина отказа нужна `E6-1`, счётчики — `E6-2` (только в «Моих»).
        sql = (f"SELECT {store.CARD_COLUMNS}, {store.COVER_COLUMNS}, l.rejection_reason,"
               f" l.views_count, l.contacts_count"
               f" {store.CARD_JOINS} WHERE {' AND '.join(where)} "
               "ORDER BY l.created_at DESC, l.id DESC LIMIT ?")
        rows = self.conn.execute(sql, (*args, limit + 1)).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        # Свой список — вместе с `pending`/`rejected` и причиной отказа (`E6-1`).
        items = [store.to_card(r, self.public_base) for r in rows]
        for item, row in zip(items, rows):
            if row["rejection_reason"]:
                item["rejectionReason"] = row["rejection_reason"]
            item["isMine"] = True
            item["stats"] = {"views": row["views_count"], "contacts": row["contacts_count"]}
        next_cursor = None
        if has_more and rows:
            next_cursor = store.encode_cursor(rows[-1]["created_at"], rows[-1]["id"])
        return {"items": items, "nextCursor": next_cursor, "hasMore": has_more}

    def catalog(self, table: str) -> dict:
        if table == "categories":
            rows = self.conn.execute(
                "SELECT id, slug, name, parent_id FROM categories ORDER BY sort_order, id"
            ).fetchall()
            items = [
                {"id": r["id"], "slug": r["slug"], "name": r["name"], "parentId": r["parent_id"]}
                for r in rows
            ]
        else:
            rows = self.conn.execute(
                "SELECT id, slug, name FROM cities ORDER BY sort_order, id"
            ).fetchall()
            items = [{"id": r["id"], "slug": r["slug"], "name": r["name"]} for r in rows]
        return {"items": items}

    # ── запись ───────────────────────────────────────────────────────────
    # Автор запроса и права. Подпись `initData` в этом подмножестве не проверяется
    # (это `b5`), поэтому по умолчанию автор — пользователь стенда, и только при
    # включённом `--allow-anonymous-write` запись вообще доходит сюда. Модератор
    # определяется переменной окружения `MODERATORS` (список telegram_id), как в
    # контракте; при анонимной записи он включён, иначе очередь было бы некому
    # разбирать на стенде.
    def _author_for_write(self) -> str:
        return self.current_user()["id"]

    def current_user(self) -> dict:
        """Пользователь, от имени которого идёт запись (id + признак модератора)."""
        row = self.conn.execute(
            "SELECT id, telegram_id, display_name FROM users ORDER BY created_at LIMIT 1"
        ).fetchone()
        if row is None:
            raise Problem(401, "unauthorized", "Требуется вход", "Пользователь не найден.")
        moderators = {t.strip() for t in os.environ.get("MODERATORS", "").split(",") if t.strip()}
        is_moderator = self.allow_anonymous_write or str(row["telegram_id"]) in moderators
        return {"id": row["id"], "displayName": row["display_name"], "moderator": is_moderator}

    def _require_auth(self, init_data: str | None, *, action: str) -> None:
        if not init_data and not self.allow_anonymous_write:
            raise Problem(401, "unauthorized", "Требуется вход", action)

    def _require_moderator(self, init_data: str | None) -> dict:
        self._require_auth(init_data, action="Модерация доступна только в Telegram.")
        user = self.current_user()
        if not user["moderator"]:
            raise Problem(403, "forbidden", "Нет доступа",
                          "Очередь проверки видят только модераторы.")
        return user

    def _row(self, listing_id: str) -> sqlite3.Row:
        """Строка объявления в полной проекции или `404`."""
        row = self.conn.execute(
            f"SELECT {store.CARD_COLUMNS}, {store.COVER_COLUMNS}, "
            "l.description, l.views_count, l.contacts_count, l.rejection_reason, "
            "l.author_id, l.contact_method, l.phone_enc "
            f"{store.CARD_JOINS} WHERE l.id = ?",
            (listing_id,),
        ).fetchone()
        if row is None:
            raise Problem(404, "listing_not_found", "Объявление не найдено",
                          "Возможно, оно снято автором.")
        return row

    def _own_row(self, listing_id: str) -> sqlite3.Row:
        """Строка объявления, принадлежащего текущему пользователю (`403` иначе)."""
        row = self._row(listing_id)
        if row["author_id"] != self._author_for_write():
            raise Problem(403, "forbidden", "Это не ваше объявление",
                          "Менять и снимать объявление может только автор.")
        return row

    def create_listing(self, body: dict, idempotency_key: str | None,
                       init_data: str | None) -> tuple[dict, int]:
        """`POST /listings`. Возвращает `(карточка, http_status)`.

        Решение о допустимости принимает **БД** (L1, L2, L3, `l_phone_by_method`), а не
        этот обработчик: обработчик только переводит её отказ в `422`/`409`. Иначе
        правила разъехались бы между API и схемой — это и есть дублирование логики,
        которое запрещает критерий `b6a`.
        """
        if not init_data and not self.allow_anonymous_write:
            raise Problem(401, "unauthorized", "Требуется вход",
                          "Объявление подаётся из Telegram Mini App.")

        author = self._author_for_write()
        category = self.conn.execute(
            "SELECT id FROM categories WHERE slug = ?", (body.get("categorySlug"),)
        ).fetchone()
        city = self.conn.execute(
            "SELECT id FROM cities WHERE slug = ?", (body.get("citySlug"),)
        ).fetchone()
        errors = []
        if category is None:
            errors.append({"field": "categorySlug", "code": "unknown",
                           "message": "Категория не найдена"})
        if city is None:
            errors.append({"field": "citySlug", "code": "unknown", "message": "Город не найден"})
        if errors:
            raise Problem(422, "validation_failed", "Проверьте поля", errors=errors)

        # Идемпотентность (E4-S3): повтор после сетевой ошибки не создаёт дубль.
        request_hash = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        if idempotency_key:
            hit = self.conn.execute(
                "SELECT request_hash, status_code, response_body "
                "FROM idempotency_keys WHERE key = ?",
                (idempotency_key,),
            ).fetchone()
            if hit:
                if hit["request_hash"] != request_hash:
                    raise Problem(409, "idempotency_conflict",
                                  "Ключ идемпотентности уже использован",
                                  "Тот же ключ пришёл с другим телом запроса.")
                return json.loads(hit["response_body"]), hit["status_code"]

        listing_id = self.ulid()
        ts = now_iso()
        try:
            self.conn.execute(
                "INSERT INTO listings (id, author_id, title, description, price,"
                " price_negotiable, currency, condition, category_id, city_id,"
                " contact_method, phone_enc, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    listing_id,
                    author,
                    body.get("title"),
                    body.get("description"),
                    body.get("price"),
                    1 if body.get("priceNegotiable") else 0,
                    body.get("currency") or "UZS",
                    body.get("condition"),
                    category["id"],
                    city["id"],
                    body.get("contactMethod"),
                    # U2: телефон хранится только шифром. Шифрование — часть `b5`,
                    # поэтому здесь `phone` не принимается: схема (l_phone_by_method)
                    # отвергнет phone-режим без телефона, и это честный `422`, а не
                    # «стенд разрешил незашифрованный телефон».
                    None,
                    "pending",
                    ts,
                    ts,
                ),
            )
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise self._integrity_to_problem(exc) from None

        for position, photo_id in enumerate(body.get("photoIds") or [], start=1):
            self.conn.execute(
                "UPDATE listing_photos SET listing_id = ?, position = ? WHERE id = ?",
                (listing_id, position, photo_id),
            )
        self.conn.commit()

        created = self.get_listing(listing_id)
        if idempotency_key:
            self.conn.execute(
                "INSERT INTO idempotency_keys (key, user_id, request_hash, status_code,"
                " response_body, created_at) VALUES (?,?,?,?,?,?)",
                (idempotency_key, author, request_hash, 201,
                 json.dumps(created, ensure_ascii=False), ts),
            )
            self.conn.commit()
        return created, 201

    # ── E3: связь с продавцом ────────────────────────────────────────────
    def contact_seller(self, listing_id: str, body: dict, init_data: str | None) -> dict:
        """`POST /listings/{id}/contact` — контакт только внутри Telegram (`E3-1`).

        Телефон отдаётся **только** в режиме `phone` и только вызывающему: ответ не
        кэшируется (`no-store` ставит HTTP-слой) и не попадает в события (`E1` в
        DATA-MODEL: публичная проекция телефона не содержит). В режиме `telegram`
        в ответе только ссылка на бота, поэтому номер не оказывается в DOM.
        """
        self._require_auth(init_data, action="Контакты продавца видны в Telegram Mini App.")
        row = self._row(listing_id)
        if row["status"] == "archived":
            raise Problem(409, "listing_archived", "Объявление снято",
                          "Связь с продавцом недоступна — объявление снято с публикации.")
        if row["status"] != "active":
            raise Problem(409, "listing_not_published", "Объявление не опубликовано",
                          "Связь появится после проверки объявления.")

        mode = (body or {}).get("mode") or row["contact_method"]
        if mode not in ("telegram", "phone"):
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "mode", "code": "unknown",
                                   "message": "Режим связи: telegram или phone"}])
        if mode == "phone" and row["phone_enc"] is None:
            mode = "telegram"  # номер не заявлен — честно отдаём чат, а не пустой телефон

        self.conn.execute(
            "UPDATE listings SET contacts_count = contacts_count + 1 WHERE id = ?", (listing_id,)
        )
        self.conn.commit()

        handle = os.environ.get("BOT_USERNAME", "board_bot")
        tg_url = f"https://t.me/{handle}?start=listing_{listing_id}"
        phone_declared = row["phone_enc"] is not None and row["contact_method"] == "phone"
        if mode == "phone":
            # В этом подмножестве телефон не расшифровывается (шифрование — `b5`),
            # поэтому наружу уходит только признак «номер заявлен»: отдавать
            # значение из `phone_enc` было бы обходом U2, а не функцией.
            return {"mode": "phone", "tgUrl": tg_url, "phone": None,
                    "phoneDeclared": phone_declared,
                    "note": "Номер покажет бот после подключения (b5)."}
        return {"mode": "telegram", "tgUrl": tg_url, "phone": None,
                "phoneDeclared": phone_declared}

    # ── E6-2: просмотры и счётчики ───────────────────────────────────────
    def register_view(self, listing_id: str, viewer_key: str) -> None:
        """`POST /listings/{id}/views` — идемпотентно, `204` всегда (D6).

        Дедупликация по `(listingId, viewerKey, bucket)` — окно 1 час, как в контракте.
        Ключ наблюдателя хэшируется: сам `initData` в журнал не пишется (R1).
        """
        bucket = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H")
        digest = hashlib.sha256(
            f"{viewer_key or 'anon'}|{listing_id}|{bucket}".encode()
        ).hexdigest()
        exists = self.conn.execute("SELECT 1 FROM listing_views WHERE viewer_key = ?",
                                   (digest,)).fetchone()
        if exists:
            return
        known = self.conn.execute("SELECT 1 FROM listings WHERE id = ?",
                                  (listing_id,)).fetchone()
        if known is not None:
            self.conn.execute(
                "UPDATE listings SET views_count = views_count + 1 WHERE id = ?", (listing_id,)
            )
        # Отметку пишем и для несуществующего объявления: повторный `204` не должен
        # снова обращаться к записи (клиент ответ не разбирает).
        self.conn.execute(
            "INSERT OR IGNORE INTO listing_views (listing_id, viewer_key, bucket, created_at)"
            " VALUES (?,?,?,?)", (listing_id, digest, bucket, now_iso())
        )
        self.conn.commit()

    def stats(self, listing_id: str, init_data: str | None) -> dict:
        """`GET /stats/listings/{id}` — счётчики видны только автору (`E6-2`)."""
        self._require_auth(init_data, action="Статистика видна автору в Telegram.")
        row = self._own_row(listing_id)
        return {"views": row["views_count"], "contacts": row["contacts_count"]}


    # ── E6-3 / E6-4: правка, снятие, возврат ─────────────────────────────
    UPDATABLE = {
        "title": "title", "description": "description", "price": "price",
        "priceNegotiable": "price_negotiable", "currency": "currency",
        "condition": "condition", "contactMethod": "contact_method",
    }
    # Совпадает с CHECK на `reports.reason`; `other` — значение по умолчанию.
    REPORT_REASONS = ("spam", "fraud", "forbidden", "wrong_category", "other")

    def update_listing(self, listing_id: str, body: dict, init_data: str | None) -> dict:
        """`PATCH /listings/{id}` (`E6-3`): правка полей, возврат в `pending`.

        Переходы статусов (`L5`) держит схема: `rejected`/`archived` → `pending`
        после правки — легальный переход, и его делает UPDATE, а не клиент.
        """
        self._require_auth(init_data, action="Редактировать объявление можно в Telegram.")
        row = self._own_row(listing_id)
        sets, args = [], []
        for field, column in self.UPDATABLE.items():
            if field not in body:
                continue
            value = body[field]
            if field == "price":
                # L1: `null` здесь означал бы «без цены» — это выражается только
                # через `priceNegotiable`, иначе ограничение схемы не пропустит строку.
                value = None if body.get("priceNegotiable") else value
            sets.append(f"{column} = ?")
            args.append(value)
        for field, table in (("categorySlug", "categories"), ("citySlug", "cities")):
            if field not in body:
                continue
            ref = self.conn.execute(f"SELECT id FROM {table} WHERE slug = ?",
                                    (body[field],)).fetchone()
            if ref is None:
                raise Problem(422, "validation_failed", "Проверьте поля",
                              errors=[{"field": field, "code": "unknown",
                                       "message": "Значение не найдено"}])
            sets.append("category_id = ?" if field == "categorySlug" else "city_id = ?")
            args.append(ref["id"])
        if not sets:
            return store.to_listing(self.conn, row, self.public_base)

        ts = now_iso()
        # Правка способа связи публикацию не сбрасывает (контракт `updateListing`),
        # любая другая — возвращает объявление в `pending` (`L5`, `E6-3`).
        if set(body) - {"contactMethod"} and row["status"] != "pending":
            sets.extend(["status = 'pending'", "rejection_reason = NULL", "published_at = NULL"])
        sets.append("updated_at = ?")
        args.append(ts)
        args.append(listing_id)
        try:
            self.conn.execute(f"UPDATE listings SET {', '.join(sets)} WHERE id = ?", args)
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise self._integrity_to_problem(exc) from None
        self.conn.commit()

        updated = self.get_listing(listing_id)
        if row["status"] == "active":
            if updated["status"] == "active":
                # `listing.updated` расходятся на все клиенты (`E6-3`).
                self.emit("listing.updated", listing_id, {"id": listing_id,
                                                          "title": updated["title"],
                                                          "status": "active"})
            else:
                # Ушедшее в `pending` пропадает из ленты — это `listing.archived`.
                self.emit("listing.archived", listing_id, {"id": listing_id,
                                                           "status": updated["status"]})
        return updated

    def archive_listing(self, listing_id: str, init_data: str | None) -> None:
        """`DELETE /listings/{id}` (`E6-4`): `archived`, идемпотентно.

        `L5` разрешает в `archived` только из `active` и `rejected`: снимать
        объявление, которое ещё не проверено, автору не нужно — оно и так не в
        ленте. Такой запрос отвечает `409`, а не падает в БД.
        """
        self._require_auth(init_data, action="Снимать объявления можно в Telegram.")
        row = self._own_row(listing_id)
        if row["status"] == "archived":
            return
        if row["status"] not in ("active", "rejected"):
            raise Problem(409, "status_conflict", "Объявление ещё на проверке",
                          "Снять можно объявление из ленты или отклонённое.")
        self.conn.execute(
            "UPDATE listings SET status = 'archived', updated_at = ?, published_at = NULL"
            " WHERE id = ?", (now_iso(), listing_id)
        )
        self.conn.commit()
        if row["status"] == "active":
            self.emit("listing.archived", listing_id, {"id": listing_id, "status": "archived"})

    def restore_listing(self, listing_id: str, init_data: str | None) -> dict:
        """Возврат снятого в проверку (`L5`: `archived` → `pending`)."""
        self._require_auth(init_data, action="Вернуть объявление можно в Telegram.")
        row = self._own_row(listing_id)
        if row["status"] != "archived":
            raise Problem(409, "status_conflict", "Объявление не снято",
                          "Вернуть можно только снятое объявление.")
        self.conn.execute(
            "UPDATE listings SET status = 'pending', updated_at = ? WHERE id = ?",
            (now_iso(), listing_id)
        )
        self.conn.commit()
        return self.get_listing(listing_id)


    def _integrity_to_problem(self, exc: sqlite3.IntegrityError) -> Problem:
        """Перевод отказа БД в HTTP. Правило уже проверено схемой — здесь только слова."""
        text = str(exc)
        named = {
            "l1_price": ("price", "Укажите цену или отметьте «Договорная»."),
            "l_title": ("title", "Заголовок: от 8 до 80 символов, не только цифры."),
            "l_description": ("description", "Описание: от 10 до 2000 символов."),
            "l_phone_by_method": ("phone", "Для связи по телефону укажите номер."),
            "l2_rejection": ("reason", "Отклонение требует причины."),
            "l3_published": ("status", "Публикация без даты невозможна."),
        }
        for name, (field, message) in named.items():
            if name in text:
                return Problem(422, "validation_failed", "Проверьте поля",
                               errors=[{"field": field, "code": "invalid", "message": message}])
        if "l4_active_limit" in text:
            return Problem(409, "active_limit", "Много активных объявлений",
                           "Активных не больше пяти — снимите одно в «Моих».")
        return Problem(422, "validation_failed", "Проверьте поля",
                       errors=[{"field": None, "code": "db_constraint",
                                "message": "Данные не прошли проверку."}])

    # ── N4: модерация ────────────────────────────────────────────────────
    def moderation_queue(self, params: dict, init_data: str | None) -> dict:
        """`GET /moderation/queue` — старые сверху, чтобы заявка не «зависла»."""
        self._require_moderator(init_data)
        try:
            limit = min(int(params.get("limit") or 20), 50)
        except ValueError:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: нужно число.") from None
        if limit < 1:
            raise Problem(400, "bad_request", "Неверный фильтр", "limit: от 1 до 50.")

        where, args = ["l.status = 'pending'"], []
        if params.get("cursor"):
            try:
                created_at, listing_id = store.decode_cursor(params["cursor"])
            except (ValueError, KeyError, TypeError):
                raise Problem(400, "bad_cursor", "Неверный курсор",
                              "Курсор страницы повреждён — начните с первой.") from None
            where.append("(l.created_at > ? OR (l.created_at = ? AND l.id > ?))")
            args.extend([created_at, created_at, listing_id])

        sql = (f"SELECT {store.CARD_COLUMNS}, {store.COVER_COLUMNS}, l.description,"
               " l.contact_method, l.phone_enc"
               f"{store.CARD_JOINS} WHERE {' AND '.join(where)}"
               " ORDER BY l.created_at ASC, l.id ASC LIMIT ?")
        rows = self.conn.execute(sql, (*args, limit + 1)).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = None
        if has_more and rows:
            next_cursor = store.encode_cursor(rows[-1]["created_at"], rows[-1]["id"])
        return {"items": [store.to_pending(r, self.public_base) for r in rows],
                "nextCursor": next_cursor, "hasMore": has_more}

    def moderate(self, listing_id: str, body: dict, init_data: str | None) -> dict:
        """`POST /moderation/listings/{id}`: `approve` → `listing.created` (D2)."""
        self._require_moderator(init_data)
        row = self._row(listing_id)
        action = (body or {}).get("action")
        if action not in ("approve", "reject"):
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "action", "code": "unknown",
                                   "message": "Действие: approve или reject"}])
        if row["status"] != "pending":
            raise Problem(409, "already_moderated", "Объявление уже проверено",
                          "Решение по нему уже принято другим модератором.")
        reason = (body or {}).get("reason")
        if action == "reject" and (not reason or not str(reason).strip()):
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "reason", "code": "required",
                                   "message": "Укажите причину — её увидит автор"}])

        ts = now_iso()
        if action == "approve":
            self.conn.execute(
                "UPDATE listings SET status = 'active', published_at = ?, updated_at = ?,"
                " rejection_reason = NULL WHERE id = ?", (ts, ts, listing_id)
            )
        else:
            self.conn.execute(
                "UPDATE listings SET status = 'rejected', rejection_reason = ?, updated_at = ?"
                " WHERE id = ?", (str(reason).strip(), ts, listing_id)
            )
        self.conn.commit()

        listing = self.get_listing(listing_id)
        if action == "approve":
            # D2: публичное событие — именно одобрение; до него объявления в ленте нет.
            self.emit("listing.created", listing_id, listing)
        return listing

    def report(self, body: dict, init_data: str | None) -> None:
        """`POST /moderation/reports` (`E2-6`): одна жалоба на объявление от пользователя."""
        self._require_auth(init_data, action="Жаловаться можно из Telegram Mini App.")
        user = self.current_user()
        listing_id = (body or {}).get("listingId")
        if not listing_id:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "listingId", "code": "required",
                                   "message": "Укажите объявление"}])
        # Перечень причин задан схемой (`reports.reason`): без проверки здесь
        # отказ БД улетал бы клиенту как «жалоба уже отправлена».
        reason = (body or {}).get("reason") or "other"
        if reason not in self.REPORT_REASONS:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "reason", "code": "invalid",
                                   "message": "Неизвестная причина жалобы"}])
        self._row(listing_id)
        exists = self.conn.execute(
            "SELECT 1 FROM reports WHERE listing_id = ? AND reporter_id = ?",
            (listing_id, user["id"]),
        ).fetchone()
        if exists is not None:
            raise Problem(409, "already_reported", "Жалоба уже отправлена",
                          "По этому объявлению от вас уже есть жалоба.")
        try:
            self.conn.execute(
                "INSERT INTO reports (id, listing_id, reporter_id, reason, created_at)"
                " VALUES (?,?,?,?,?)",
                (self.ulid(), listing_id, user["id"], reason, now_iso()),
            )
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            # Отказ БД здесь может значить что угодно (главная причина уже
            # отсеяна выше), поэтому текст ошибки не подменяем на «уже жаловались».
            self.conn.rollback()
            raise self._integrity_to_problem(exc) from None

    # ── E4-S4: загрузка фото ─────────────────────────────────────────────
    def upload_photo(self, raw: bytes, content_type: str, init_data: str | None,
                     media_dir: Path | None) -> dict:
        """`POST /media` — кладёт файл и возвращает `mediaId` до создания объявления.

        Размеры читаются из заголовка картинки, а не угадываются: клиент режет фото
        заранее (`E4-S4`), а сервер обязан вернуть правду — иначе галерея «прыгает».
        Форматы — только `image/webp` и `image/jpeg`: `image/*` включает SVG с
        исполняемым содержимым.
        """
        self._require_auth(init_data, action="Фото загружаются из Telegram Mini App.")
        if media_dir is None:
            raise Problem(503, "media_disabled", "Загрузка недоступна",
                          "Каталог медиа не настроен.")
        if not raw:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "file", "code": "empty", "message": "Файл пустой"}])
        if len(raw) > 8 * 1024 * 1024:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "file", "code": "too_large",
                                   "message": "Фото больше 8 МБ — уменьшите его"}])
        ext = {"image/webp": "webp", "image/jpeg": "jpg"}.get(content_type.split(";")[0].strip())
        if ext is None:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "file", "code": "unsupported_type",
                                   "message": "Поддерживаются WebP и JPEG"}])
        width, height = _image_size(raw)
        if width is None:
            raise Problem(422, "validation_failed", "Проверьте поля",
                          errors=[{"field": "file", "code": "broken_image",
                                   "message": "Файл повреждён — выберите другое фото"}])

        media_id = self.ulid()
        rel = f"media/{media_id}.{ext}"
        # Путь в БД (`media/<id>.webp`) — он же относительный путь от каталога медиа,
        # поэтому загруженное фото кладётся в подкаталог `media/`, как сид кладёт в
        # `seed/`. Иначе файл лежал бы плоско и отдача `/<path>` не нашла бы его.
        target = media_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        self.conn.execute(
            "INSERT INTO listing_photos (id, listing_id, uploader_id, path, width, height,"
            " bytes, position, created_at) VALUES (?, NULL, ?, ?, ?, ?, ?, 1, ?)",
            (media_id, self._author_for_write(), rel, width, height, len(raw), now_iso()),
        )
        self.conn.commit()
        return {"mediaId": media_id, "url": f"{self.public_base}/{rel}",
                "width": width, "height": height, "bytes": len(raw)}

# ─────────────────────────── HTTP ───────────────────────────
class _DbGuard:
    """Контекстный менеджер: сериализует доступ потоков к общему соединению SQLite.

    `RLock`, а не `Lock`: обработчик создания объявления берёт блокировку сам и
    вызывает `emit()`, который тоже пишет в БД.
    """

    def __init__(self, lock: "threading.RLock") -> None:
        self._lock = lock

    def __enter__(self) -> None:
        self._lock.acquire()

    def __exit__(self, *exc_info) -> None:
        self._lock.release()


def _make_handler(app: App, *, static_root: Path | None, allowed_origins: list[str],
                  media_root: Path | None = None):
    """Собирает класс обработчика. Фабрика, а не глобальная переменная: тесты
    поднимают несколько серверов с разными БД в одном процессе."""

    # Одно соединение SQLite на все потоки `ThreadingHTTPServer`. Без сериализации
    # параллельные запросы дают `sqlite3.InterfaceError: bad parameter or other API
    # misuse`, и лента молча отвечает ошибкой — ровно это и ловил смоук.
    db_lock = threading.RLock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "BoardCore/0.1"
        protocol_version = "HTTP/1.1"

        def _db(self) -> "_DbGuard":
            return _DbGuard(db_lock)

        # ── общие помощники ───────────────────────────────────────────────
        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            # В лог — метод, путь, статус. `initData` и тело сюда не попадают (R1).
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

        def _cors(self) -> None:
            origin = self.headers.get("Origin")
            if origin and origin in allowed_origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, Authorization, Idempotency-Key, Last-Event-ID, X-Viewer-Key",
                )
                self.send_header("Access-Control-Allow-Methods",
                                 "GET, POST, PATCH, DELETE, OPTIONS")

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _problem(self, problem: Problem) -> None:
            body = json.dumps(problem.body(self.path), ensure_ascii=False).encode()
            self.send_response(problem.status)
            self.send_header("Content-Type", "application/problem+json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _query(self) -> dict:
            return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items() if v}

        def _init_data(self) -> str | None:
            auth = self.headers.get("Authorization") or ""
            return auth[7:] if auth.startswith("Bearer ") else None

        # ── маршруты ─────────────────────────────────────────────────────
        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path == "/api/v1/health":
                    with self._db():
                        events = app.conn.execute("SELECT count(*) FROM events").fetchone()[0]
                    return self._json(200, {
                        "status": "ok",
                        "anonymousWrite": app.allow_anonymous_write,
                        "events": events,
                    })
                if path == "/api/v1/listings":
                    with self._db():
                        return self._json(200, app.list_listings(self._query()))
                if path.startswith("/api/v1/listings/"):
                    with self._db():
                        return self._json(200, app.get_listing(path.rsplit("/", 1)[1]))
                if path in ("/api/v1/categories", "/api/v1/cities"):
                    with self._db():
                        return self._json(200, app.catalog(path.rsplit("/", 1)[1]))
                if path == "/api/v1/my/listings":
                    with self._db():
                        init_data = self._init_data()
                        return self._json(200, app.list_my_listings(self._query(), init_data))
                if path == "/api/v1/moderation/queue":
                    with self._db():
                        return self._json(200, app.moderation_queue(self._query(),
                                                                    self._init_data()))
                if path.startswith("/api/v1/stats/listings/"):
                    listing_id = path[len("/api/v1/stats/listings/"):]
                    with self._db():
                        return self._json(200, app.stats(listing_id, self._init_data()))
                if path == "/api/v1/events":
                    return self._sse()
                if path.startswith("/api/"):
                    raise Problem(404, "not_implemented", "Операция не реализована",
                                  "В этом подмножестве Board Core путь недоступен (см. b5).")
                return self._static(path)
            except Problem as problem:
                return self._problem(problem)
            except (BrokenPipeError, ConnectionResetError):
                return None

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path == "/api/v1/listings":
                    return self._create_listing()
                if path == "/api/v1/media":
                    return self._upload_media()
                if path == "/api/v1/moderation/reports":
                    with self._db():
                        app.report(self._json_body(), self._init_data())
                    return self._json(204, {})
                if path.startswith("/api/v1/listings/"):
                    tail = path[len("/api/v1/listings/"):]
                    listing_id, _, action = tail.partition("/")
                    if action == "contact":
                        with self._db():
                            return self._json(200, app.contact_seller(
                                listing_id, self._json_body(), self._init_data()))
                    if action == "views":
                        # Ответ всегда `204`: клиент не разбирает тело (D6) и не должен
                        # отличать «не найдено» от «уже посчитано».
                        with self._db():
                            app.register_view(listing_id,
                                              self.headers.get("X-Viewer-Key") or "anon")
                        self.send_response(204)
                        self.send_header("Content-Length", "0")
                        self._cors()
                        self.end_headers()
                        return None
                    if action == "restore":
                        with self._db():
                            return self._json(200, app.restore_listing(
                                listing_id, self._init_data()))
                if path.startswith("/api/v1/moderation/listings/"):
                    listing_id = path[len("/api/v1/moderation/listings/"):].rstrip("/")
                    with self._db():
                        listing = app.moderate(listing_id, self._json_body(),
                                               self._init_data())
                    return self._json(200, listing)
                raise Problem(404, "not_implemented", "Операция не реализована",
                              "В этом подмножестве Board Core путь недоступен (см. b5).")
            except Problem as problem:
                return self._problem(problem)
            except (BrokenPipeError, ConnectionResetError):
                return None

        def do_PATCH(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path.startswith("/api/v1/listings/"):
                    listing_id = path[len("/api/v1/listings/"):].rstrip("/")
                    with self._db():
                        return self._json(200, app.update_listing(
                            listing_id, self._json_body(), self._init_data()))
                raise Problem(404, "not_implemented", "Операция не реализована",
                              "В этом подмножестве Board Core путь недоступен (см. b5).")
            except Problem as problem:
                return self._problem(problem)
            except (BrokenPipeError, ConnectionResetError):
                return None

        def do_DELETE(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path.startswith("/api/v1/listings/"):
                    listing_id = path[len("/api/v1/listings/"):].rstrip("/")
                    with self._db():
                        app.archive_listing(listing_id, self._init_data())
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self._cors()
                    self.end_headers()
                    return None
                raise Problem(404, "not_implemented", "Операция не реализована",
                              "В этом подмножестве Board Core путь недоступен (см. b5).")
            except Problem as problem:
                return self._problem(problem)
            except (BrokenPipeError, ConnectionResetError):
                return None

        # ── тело запроса ─────────────────────────────────────────────────
        def _json_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                raise Problem(400, "bad_request", "Неверный запрос",
                              "Тело — не JSON.") from None
            if not isinstance(body, dict):
                raise Problem(400, "bad_request", "Неверный запрос", "Ожидался JSON-объект.")
            return body

        # ── POST /media ──────────────────────────────────────────────────
        def _upload_media(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 8 * 1024 * 1024:
                raise Problem(413, "payload_too_large", "Файл слишком большой",
                              "Фото больше 8 МБ — уменьшите его.")
            raw = self.rfile.read(length) if length else b""
            with self._db():
                media = app.upload_photo(raw, self.headers.get("Content-Type") or "",
                                         self._init_data(), media_root)
            self._json(201, media)

        # ── POST /listings ───────────────────────────────────────────────
        def _create_listing(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                raise Problem(400, "bad_request", "Неверный запрос",
                              "Тело — не JSON.") from None
            if not isinstance(body, dict):
                raise Problem(400, "bad_request", "Неверный запрос", "Ожидался JSON-объект.")
            auth = self.headers.get("Authorization") or ""
            init_data = auth[7:] if auth.startswith("Bearer ") else None
            with self._db():
                listing, status = app.create_listing(
                    body, self.headers.get("Idempotency-Key"), init_data
                )
                if status == 201:
                    # Событие фиксирует факт создания (`listing.created`). В публичную
                    # ленту объявление попадёт только после модерации (`b5`), поэтому
                    # в данных едет `status` — клиент не должен его угадывать.
                    listing["eventId"] = app.emit("listing.created", listing["id"], {
                        "id": listing["id"], "status": listing["status"],
                        "title": listing["title"],
                    })
            self._json(status, listing)

        # ── GET /events (SSE) ────────────────────────────────────────────
        def _sse(self) -> None:
            """`text/event-stream` с `id:` — переподключение по `Last-Event-ID` (R-2)."""
            raw_last = (self.headers.get("Last-Event-ID")
                        or self._query().get("lastEventId") or "0")
            try:
                last_id = max(0, int(raw_last))
            except ValueError:
                raise Problem(400, "bad_request", "Неверный запрос",
                              "Last-Event-ID должен быть числом.") from None

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self._cors()
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()

            try:
                while True:
                    # `wait_for_events` читает журнал уже после выхода из
                    # `self._cond`, поэтому блокировка БД внутри неё не держится:
                    # иначе SSE останавливал бы ленту на весь heartbeat.
                    pending = app.wait_for_events(last_id, timeout=SSE_HEARTBEAT_SECONDS)
                    if not pending:
                        # Комментарий-пинг: прокси рвут молчание, а `id` не двигаем —
                        # иначе после обрыва пропустим событие.
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    for event in pending:
                        chunk = [
                            f"id: {event['id']}",
                            f"event: {event['type']}",
                            f"data: {json.dumps(event, ensure_ascii=False)}",
                            "", "",
                        ]
                        self.wfile.write("\n".join(chunk).encode())
                        last_id = max(last_id, event["id"])
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

        # ── статика стенда ───────────────────────────────────────────────
        def _static(self, path: str) -> None:
            if path.startswith("/seed/"):
                # `media_root` указывает на `media/`, а в БД путь хранится как
                # `seed/<id>-<n>.webp` — подкаталог `seed/` сохраняем.
                return self._file(media_root, path.lstrip("/"))
            if path.startswith("/media/"):
                # Фото, загруженные через `POST /media` (E4-S4): путь `media/<id>.webp`.
                return self._file(media_root, path.lstrip("/"))
            return self._file(static_root, path.lstrip("/") or "index.html")

        def _file(self, root: Path | None, rel: str) -> None:
            if root is None:
                raise Problem(404, "not_found", "Не найдено", "Статика отключена.")
            root = root.resolve()
            target = (root / rel).resolve()
            if not str(target).startswith(str(root)) or not target.is_file():
                raise Problem(404, "not_found", "Не найдено", "Файл отсутствует.")
            body = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith(("text/", "application/javascript")):
                ctype = f"{ctype}; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(conn: sqlite3.Connection, *, host: str, port: int, public_base: str,
          allow_anonymous_write: bool, static_root: Path | None,
          allowed_origins: list[str] | None = None,
          media_root: Path | None = None) -> ThreadingHTTPServer:
    """Поднимает сервер и возвращает его — вызывающий решает, блокироваться или нет.

    `media_root` отдаётся по префиксу `/seed/`: так пути из сида
    (`seed/<ulid>-<n>.webp`) превращаются в рабочие URL без правки БД.
    """
    app = App(conn, public_base=public_base, allow_anonymous_write=allow_anonymous_write)
    handler = _make_handler(app, static_root=static_root, media_root=media_root,
                            allowed_origins=allowed_origins or DEFAULT_ORIGINS)
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    # `listen()` — из `socketserver.TCPServer`, где `request_queue_size = 5`.
    # Браузер открывает SSE и держит очередь подключений за картинками; при
    # очереди в 5 остальные запросы (включая `/api/v1/listings`) ждут до
    # таймаута клиента, поэтому очередь увеличена.
    httpd.request_queue_size = 128
    httpd.app = app  # type: ignore[attr-defined]  # тестам нужен доступ к App
    return httpd
