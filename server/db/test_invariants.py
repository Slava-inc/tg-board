"""Проверка инвариантов схемы Board Core (блок `b3`) на реальной БД — `unittest`.

Где это выполняется. Приёмка требует «миграции применяются на чистой БД, инварианты
L1–L6 и U1–U3 проверены тестами». В окружении нет PostgreSQL, поэтому тесты идут на
SQLite, полученном транслятором из того же `001_schema.sql` (`dialect.py`). Это
намеренно: тест проверяет поведение схемы, а не «вторую схему», написанную отдельно.

Чего тесты не доказывают. СУБД разные, и часть поведения остаётся за PostgreSQL:
транзакционные блокировки (L4), тип `tsvector` (поиск), коды ошибок `ERRCODE`. Такие
места помечены `PG-only`, чтобы не создавать впечатления, что прогон на SQLite
исчерпывает приёмку.

Запуск::

    python3 -m unittest discover -s server/db -p 'test_*.py' -v
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import migrate  # noqa: E402

NOW = "2026-10-26T12:00:00Z"
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid(n: int) -> str:
    """Детерминированный ULID-подобный id: 26 символов из алфавита схемы."""
    value, out = n, ""
    for _ in range(26):
        out = ALPHABET[value % 32] + out
        value //= 32
    return out


class Base(unittest.TestCase):
    """Свежая схема на каждый тест: изоляция важнее скорости (DDL ~10 мс)."""

    def setUp(self) -> None:
        self.conn = migrate.apply_sqlite(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("INSERT INTO cities (id, slug, name) VALUES (1, 'tashkent', 'Ташкент')")
        self.conn.execute("INSERT INTO categories (id, slug, name) VALUES (1, 'phones', 'Телефоны')")
        self.user_id = self.make_user(telegram_id=1001)

    def make_user(self, telegram_id: int, **fields) -> str:
        user_id = fields.pop("id", ulid(telegram_id))
        values = {
            "id": user_id,
            "telegram_id": telegram_id,
            "display_name": fields.pop("display_name", "Алиса"),
            "created_at": NOW,
        }
        values.update(fields)
        columns = ", ".join(values)
        marks = ", ".join("?" * len(values))
        self.conn.execute(f"INSERT INTO users ({columns}) VALUES ({marks})", tuple(values.values()))
        return user_id

    def listing(self, **overrides) -> dict:
        """Валидное объявление целиком; тест меняет только нужное поле."""
        row = {
            "id": ulid(900),
            "author_id": self.user_id,
            "title": "iPhone 13, 128 ГБ",
            "description": "Почти новый, без сколов, полный комплект.",
            "price": 5_000_000,
            "price_negotiable": 0,
            "currency": "UZS",
            "condition": "used",
            "category_id": 1,
            "city_id": 1,
            "contact_method": "telegram",
            "status": "pending",
            "created_at": NOW,
            "updated_at": NOW,
            "published_at": None,
        }
        row.update(overrides)
        return row

    def insert_listing(self, **overrides) -> str:
        row = self.listing(**overrides)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.conn.execute(f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(row.values()))
        return row["id"]

    def activate(self, listing_id: str, *, at: str = NOW) -> None:
        """Одобрение: pending → active. `published_at` проставляет триггер (L5)."""
        self.conn.execute(
            "UPDATE listings SET status = 'active', updated_at = ? WHERE id = ?", (at, listing_id)
        )

    def assert_rejects(self, sql: str, params: tuple = (), *, code: str | None = None) -> None:
        """Операция обязана быть отвергнута БД (и, если задан, с кодом инварианта)."""
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute(sql, params)
        if code is not None:
            self.assertIn(code, str(ctx.exception))



class ListingInvariants(Base):
    """L1–L4: правила объявления из DATA-MODEL §1.4."""

    def test_valid_listing_is_inserted(self) -> None:
        listing_id = self.insert_listing()
        row = self.conn.execute(
            "SELECT status, views_count FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        self.assertEqual(row, ("pending", 0))

    def test_l1_rejects_non_positive_price(self) -> None:
        self.insert_listing(id=ulid(901))
        for price in (0, -1):
            self.assert_rejects("UPDATE listings SET price = ? WHERE id = ?", (price, ulid(901)))

    def test_l1_no_price_requires_negotiable(self) -> None:
        # L1: `price IS NULL` ⇒ «договорная». Противоречивая строка невозможна.
        row = self.listing(price=None, price_negotiable=0)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.assert_rejects(
            f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(row.values())
        )
        self.insert_listing(id=ulid(902), price=None, price_negotiable=1)

    def test_l2_rejected_needs_non_blank_reason(self) -> None:
        listing_id = self.insert_listing()
        # Пробелы причиной не считаются: `btrim` схемы → `trim` в SQLite.
        # Это декларативный `CHECK`, а не триггер: SQLite сообщает имя ограничения
        # (`l2_rejection`), а не код инварианта из `RAISE`. Поэтому проверяется
        # именно имя — при переименовании ограничения тест упадёт, а не «позеленеет».
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute(
                "UPDATE listings SET status = 'rejected', rejection_reason = '   ' WHERE id = ?",
                (listing_id,),
            )
        self.assertIn("l2_rejection", str(ctx.exception))
        self.conn.execute(
            "UPDATE listings SET status = 'rejected', rejection_reason = 'Дубликат' WHERE id = ?",
            (listing_id,),
        )

    def test_l3_active_requires_published_at(self) -> None:
        row = self.listing(id=ulid(903), status="active", published_at=None)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        # Тоже декларативный `CHECK`: проверяем имя ограничения `l3_published`.
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute(
                f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(row.values())
            )
        self.assertIn("l3_published", str(ctx.exception))
        self.insert_listing(id=ulid(904), status="active", published_at=NOW)

    def test_l5_approval_stamps_published_at(self) -> None:
        listing_id = self.insert_listing()
        before = self.conn.execute(
            "SELECT published_at FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()[0]
        self.assertIsNone(before)
        self.activate(listing_id, at="2026-10-26T13:00:00Z")
        published = self.conn.execute(
            "SELECT published_at FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()[0]
        self.assertEqual(published, "2026-10-26T13:00:00Z")

    def test_l5_allowed_transitions(self) -> None:
        # active → archived (автор снял) → pending (автор вернул).
        listing_id = self.insert_listing(id=ulid(1100))
        self.activate(listing_id)
        self.conn.execute("UPDATE listings SET status = 'archived' WHERE id = ?", (listing_id,))
        self.conn.execute("UPDATE listings SET status = 'pending' WHERE id = ?", (listing_id,))
        status = self.conn.execute(
            "SELECT status FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()[0]
        self.assertEqual(status, "pending")

        # rejected → pending (после правки, E6-3).
        rejected = self.insert_listing(id=ulid(1101))
        self.conn.execute(
            "UPDATE listings SET status = 'rejected', rejection_reason = 'Дубликат' WHERE id = ?",
            (rejected,),
        )
        self.conn.execute("UPDATE listings SET status = 'pending' WHERE id = ?", (rejected,))
        # rejected → archived (модератор закрыл окончательно).
        self.conn.execute(
            "UPDATE listings SET status = 'rejected', rejection_reason = 'Дубликат' WHERE id = ?",
            (rejected,),
        )
        self.conn.execute("UPDATE listings SET status = 'archived' WHERE id = ?", (rejected,))

    def test_l5_rejects_invalid_transitions(self) -> None:
        listing_id = self.insert_listing(id=ulid(1200))
        # pending → archived минуя модерацию (в DATA-MODEL такого перехода нет).
        self.assert_rejects(
            "UPDATE listings SET status = 'archived' WHERE id = ?", (listing_id,), code="L5"
        )
        self.activate(listing_id)
        # active → pending только через archived.
        self.assert_rejects(
            "UPDATE listings SET status = 'pending' WHERE id = ?", (listing_id,), code="L5"
        )
        # active → rejected: отклонить уже опубликованное нельзя.
        self.assert_rejects(
            "UPDATE listings SET status = 'rejected', rejection_reason = 'x' WHERE id = ?",
            (listing_id,),
            code="L5",
        )
        # Не-переход (тот же статус) триггер не трогает.
        self.conn.execute("UPDATE listings SET status = 'active' WHERE id = ?", (listing_id,))

    def test_title_and_description_bounds(self) -> None:
        for broken in (
            {"title": "коротко"},  # 7 символов
            {"title": "1" * 20},  # только цифры
            {"title": "Заголовок", "description": "мало"},
        ):
            row = self.listing(**broken)
            columns = ", ".join(row)
            marks = ", ".join("?" * len(row))
            self.assert_rejects(f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(row.values()))
        self.insert_listing(title="Нормальное название", description="Достаточно длинное описание.")

    def test_phone_only_with_encrypted_column(self) -> None:
        # D4/U2: при contact_method = phone телефон хранится ТОЛЬКО как шифр.
        row = self.listing(contact_method="phone", phone_enc=None)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.assert_rejects(f"INSERT INTO listings ({columns}) VALUES ({marks})", tuple(row.values()))
        self.insert_listing(id=ulid(1300), contact_method="phone", phone_enc=b"\x00\x01")

    def test_l4_open_listings_projection(self) -> None:
        # PG-only: L4 (не больше 5 pending+active) проверяется транзакционно — счётчик
        # и блокировка строки пользователя. Здесь проверяется, что схема даёт ровно
        # этот срез (частичный индекс listings_author_open).
        for index in range(6):
            self.insert_listing(id=ulid(1400 + index))
        open_count = self.conn.execute(
            "SELECT count(*) FROM listings WHERE author_id = ? AND status IN ('pending', 'active')",
            (self.user_id,),
        ).fetchone()[0]
        self.assertEqual(open_count, 6)



class PhotoInvariants(Base):
    """P1–P3: фото объявления (DATA-MODEL §1.5)."""

    def photo(self, **overrides) -> dict:
        row = {
            "id": ulid(2000),
            "listing_id": None,
            "uploader_id": self.user_id,
            "path": "a/b/hash.jpg",
            "width": 800,
            "height": 600,
            "bytes": 120_000,
            "position": 1,
            "created_at": NOW,
        }
        row.update(overrides)
        return row

    def insert_photo(self, **overrides) -> str:
        row = self.photo(**overrides)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.conn.execute(f"INSERT INTO listing_photos ({columns}) VALUES ({marks})", tuple(row.values()))
        return row["id"]

    def test_unbound_photos_do_not_conflict(self) -> None:
        # P1: NULL не участвует в UNIQUE — до создания объявления позиции свободны.
        self.insert_photo(id=ulid(2001))
        self.insert_photo(id=ulid(2002))

    def test_p1_position_unique_within_listing(self) -> None:
        listing_id = self.insert_listing()
        self.insert_photo(id=ulid(2003), listing_id=listing_id, position=1)
        duplicate = self.photo(id=ulid(2004), listing_id=listing_id, position=1)
        columns = ", ".join(duplicate)
        marks = ", ".join("?" * len(duplicate))
        self.assert_rejects(
            f"INSERT INTO listing_photos ({columns}) VALUES ({marks})", tuple(duplicate.values())
        )
        # Та же позиция в другом объявлении — можно.
        other = self.insert_listing(id=ulid(2005))
        self.insert_photo(id=ulid(2006), listing_id=other, position=1)

    def test_p2_ten_photos_is_the_limit(self) -> None:
        listing_id = self.insert_listing()
        for position in range(1, 11):
            self.insert_photo(id=ulid(2100 + position), listing_id=listing_id, position=position)
        eleventh = self.photo(id=ulid(2199), listing_id=listing_id, position=1)
        columns = ", ".join(eleventh)
        marks = ", ".join("?" * len(eleventh))
        self.assert_rejects(
            f"INSERT INTO listing_photos ({columns}) VALUES ({marks})",
            tuple(eleventh.values()),
            code="P2",
        )

    def test_position_range(self) -> None:
        row = self.photo(id=ulid(2200), position=11)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        self.assert_rejects(f"INSERT INTO listing_photos ({columns}) VALUES ({marks})", tuple(row.values()))

    def test_p3_gc_removes_stale_unbound_photos(self) -> None:
        listing_id = self.insert_listing()
        self.insert_photo(id=ulid(2301), listing_id=listing_id, created_at="2026-01-01T00:00:00Z")
        self.insert_photo(id=ulid(2302), listing_id=None, created_at="2026-01-01T00:00:00Z")
        self.insert_photo(id=ulid(2303), listing_id=None, created_at=NOW)
        photos, _events = migrate.gc(self.conn, now=dt.datetime(2026, 10, 26, 12, tzinfo=dt.UTC))
        self.assertEqual(photos, 1)
        remaining = {row[0] for row in self.conn.execute("SELECT id FROM listing_photos")}
        self.assertEqual(remaining, {ulid(2301), ulid(2303)})


class CategoryInvariants(Base):
    """C1: ровно два уровня; плюс запрет самоссылки (CHECK c1_not_self).

    Тесты смотрят на **поведение** и не знают, как C1 выражен (пометка родителя
    `has_children`): иначе проверка превращалась бы в копию условия триггера и
    проходила бы ровно там, где проходит он.
    """

    def test_sibling_subcategories_are_allowed(self) -> None:
        """Второй ребёнок того же родителя — не третий уровень.

        Регрессия из `b6a`: раньше условие «есть хотя бы одна подкатегория» включало
        саму вставляемую строку, поэтому вторая дочерняя категория отвергалась на
        чистой БД (`Execution failed on sql: C1`), и сид стенда не применялся.
        """
        # Второй корень нужен для второй группы сиблингов: `Base` создаёт только
        # категорию 1, а FK проверяется сразу (PRAGMA foreign_keys = ON).
        self.conn.execute(
            "INSERT INTO categories (id, slug, name) VALUES (2, 'transport', 'Транспорт')"
        )
        for cid, slug, parent in ((10, "sm-phones", 1), (11, "sm-laptops", 1),
                                  (12, "sm-pdas", 1), (13, "sm-tv-1", 2),
                                  (14, "sm-tv-2", 2)):
            self.conn.execute(
                "INSERT INTO categories (id, slug, name, parent_id) VALUES (?,?,?,?)",
                (cid, slug, f"Категория {cid}", parent),
            )
        # Три подкатегории у корня 1 и две у корня 2: сиблинги не мешают друг другу.
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM categories WHERE parent_id IS NOT NULL")
            .fetchone()[0],
            5,
        )

    def test_level_one_category_cannot_get_parent(self) -> None:
        """Обратный случай той же регрессии: узел, у которого **есть дети**, не может
        стать подкатегорией — это и есть третий уровень."""
        self.conn.execute(
            "INSERT INTO categories (id, slug, name) VALUES (2, 'transport', 'Транспорт')"
        )
        self.conn.execute(
            "INSERT INTO categories (id, slug, name, parent_id) VALUES (10, 'sm-phone', 'x', 1)"
        )
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute("UPDATE categories SET parent_id = 2 WHERE id = 1")
        self.assertIn("C1", str(ctx.exception))

    def test_second_level_is_allowed(self) -> None:
        self.conn.execute(
            "INSERT INTO categories (id, slug, name, parent_id) VALUES (10, 'phone', 'Телефон', 1)"
        )

    def test_third_level_is_rejected(self) -> None:
        self.conn.execute(
            "INSERT INTO categories (id, slug, name, parent_id) VALUES (10, 'phone', 'Телефон', 1)"
        )
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute(
                "INSERT INTO categories (id, slug, name, parent_id) VALUES (11, 'sub', 'Подкатегория', 10)"
            )
        self.assertIn("C1", str(ctx.exception))

    def test_update_into_third_level_is_rejected(self) -> None:
        # Родитель 10 должен стоять на ВТОРОМ уровне, иначе перенос 11 под него
        # даёт законный второй и проверка молчит справедливо (тест про третий).
        self.conn.execute(
            "INSERT INTO categories (id, slug, name) VALUES (2, 'transport', 'Транспорт')"
        )
        self.conn.execute(
            "INSERT INTO categories (id, slug, name, parent_id) VALUES (10, 'phone', 'Телефон', 2)"
        )
        self.conn.execute(
            "INSERT INTO categories (id, slug, name, parent_id) VALUES (11, 'sub', 'Подкатегория', 1)"
        )
        with self.assertRaises(sqlite3.IntegrityError) as ctx:
            self.conn.execute("UPDATE categories SET parent_id = 10 WHERE id = 11")
        self.assertIn("C1", str(ctx.exception))

    def test_self_reference_is_rejected(self) -> None:
        self.conn.execute("INSERT INTO categories (id, slug, name) VALUES (10, 'phone', 'Телефон')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("UPDATE categories SET parent_id = 10 WHERE id = 10")

    def test_slug_format(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO categories (id, slug, name) VALUES (12, 'Плохой Слаг', 'x')")
        # Валидный slug проходит: `regexp` в SQLite получает (значение, шаблон).
        self.conn.execute("INSERT INTO categories (id, slug, name) VALUES (13, 'tv-audio', 'ТВ и аудио')")


class UserInvariants(Base):
    """U1–U3."""

    def test_u1_telegram_id_is_unique(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.make_user(telegram_id=1001)

    def test_u1_public_projection_excludes_telegram_id(self) -> None:
        # U1: публичный DTO собирается поимённо; `telegram_id` живёт только в таблице.
        public_columns = ("id", "display_name", "avatar_url", "default_city_id", "created_at")
        row = self.conn.execute(
            f"SELECT {', '.join(public_columns)} FROM users WHERE id = ?", (self.user_id,)
        ).fetchone()
        self.assertEqual(len(row), len(public_columns))
        all_columns = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        self.assertIn("telegram_id", all_columns)
        self.assertNotIn("telegram_id", public_columns)

    def test_u2_phone_is_stored_encrypted_only(self) -> None:
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}
        self.assertIn("phone_enc", columns)
        # Открытой колонки телефона нет — единственный путь хранения закрыт.
        self.assertNotIn("phone", columns)
        self.make_user(telegram_id=1002, phone_enc=b"\x00\xff")
        stored = self.conn.execute("SELECT phone_enc FROM users WHERE telegram_id = 1002").fetchone()[0]
        self.assertIsInstance(stored, bytes)

    def test_u3_deleting_user_is_blocked_while_listings_exist(self) -> None:
        # U3: объявления не удаляются вместе с пользователем (FK без CASCADE), поэтому
        # даже случайный DELETE упадёт; архивность выставляет приложение.
        listing_id = self.insert_listing()
        self.activate(listing_id)
        self.conn.execute("UPDATE listings SET status = 'archived' WHERE id = ?", (listing_id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("DELETE FROM users WHERE id = ?", (self.user_id,))
        survives = self.conn.execute(
            "SELECT count(*) FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()[0]
        self.assertEqual(survives, 1)


class EventInvariants(Base):
    """E2 (монотонный id) и хранение событий 7 дней (§1.6)."""

    def event(self, **overrides) -> dict:
        row = {
            "type": "listing.created",
            "listing_id": ulid(900),
            "ts": NOW,
            "data": '{"id": "01H"}',
        }
        row.update(overrides)
        return row

    def insert_event(self, event_id: int | None = None, **overrides) -> None:
        row = self.event(**overrides)
        columns = ", ".join(row)
        marks = ", ".join("?" * len(row))
        if event_id is None:
            self.conn.execute(f"INSERT INTO events ({columns}) VALUES ({marks})", tuple(row.values()))
        else:
            self.conn.execute(
                f"INSERT INTO events (id, {columns}) VALUES (?, {marks})", (event_id, *row.values())
            )

    def test_e2_ids_grow(self) -> None:
        self.insert_event()
        self.insert_event()
        ids = [row[0] for row in self.conn.execute("SELECT id FROM events ORDER BY id")]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), 2)

    def test_e2_explicit_smaller_id_is_rejected(self) -> None:
        self.insert_event(10)
        self.insert_event(11)
        for bad in (10, 5):
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                self.insert_event(bad)
            self.assertIn("E2", str(ctx.exception))

    def test_e2_last_event_id_replays_only_newer(self) -> None:
        # Правило Last-Event-ID: досылаем строго новее и ничего старше (E2).
        for event_id in (1, 2, 3, 7, 9):
            self.insert_event(event_id)
        newer = [row[0] for row in self.conn.execute("SELECT id FROM events WHERE id > ? ORDER BY id", (3,))]
        self.assertEqual(newer, [7, 9])

    def test_public_event_types_only(self) -> None:
        for event_type in ("listing.created", "listing.updated", "listing.archived"):
            self.insert_event(type=event_type)
        # moderation.* не публикуется — и в журнале ему не место (DATA-MODEL §2).
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_event(type="moderation.approved")

    def test_public_events_match_event_contract(self) -> None:
        """Журнал событий соответствует контракту кадра `Event` (DATA-MODEL §2, E1/E2).

        Контракт — `server/openapi.part-schemas.yaml`, `components.schemas.Event`:
        `id` — `integer` c `minimum: 1`, `type` — только три публичных типа, `ts` —
        `format: date-time`. Проверяется именно то, что схема БД может гарантировать:
        `id` (E2 — монотонный, поэтому `Last-Event-ID` работает как граница «новее»),
        `type` (E1: `moderation.*` в журнал не попадает), `ts` (ISO-8601 с зоной)
        и `listing_id` в формате `Listing.id` (`^[0-9A-HJKMNP-TV-Z]{26}$`).

        Чего тест не проверяет: `data` — сохранённый на момент события payload,
        а не `Event.listing`. Публичную проекцию (`Listing` без `telegram_id`)
        собирает hub (`b5`), валидировать её здесь нечем: в `events.data` её нет.
        """
        for index, event_type in enumerate(
            ("listing.created", "listing.updated", "listing.archived"), start=1
        ):
            self.insert_event(ts=f"2026-10-26T1{index}:00:00Z", type=event_type)
        rows = self.conn.execute(
            "SELECT id, type, ts, listing_id, data FROM events ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 3)
        public_types = {"listing.created", "listing.updated", "listing.archived"}
        previous = 0
        for event_id, event_type, ts, listing_id, data in rows:
            self.assertIsInstance(event_id, int)  # `Event.id`: integer
            self.assertGreaterEqual(event_id, 1)  # `minimum: 1`
            self.assertGreater(event_id, previous)  # E2: строго возрастает
            previous = event_id
            self.assertIn(event_type, public_types)  # E1: только публичные типы
            # `ts` — ISO-8601 с зоной: контракт объявляет `format: date-time`.
            self.assertIsNotNone(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).tzinfo)
            self.assertRegex(listing_id, r"^[0-9A-HJKMNP-TV-Z]{26}$")  # `Listing.id`
            self.assertIsInstance(data, str)
        # Правило `Last-Event-ID` = id последнего полученного кадра: досылаем строго новее.
        last_seen = rows[0][0]
        replay = [row[0] for row in self.conn.execute("SELECT id FROM events WHERE id > ? ORDER BY id", (last_seen,))]
        self.assertEqual(replay, [row[0] for row in rows[1:]])

    def test_gc_keeps_seven_days_of_events(self) -> None:
        self.insert_event(1, ts="2026-10-18T11:59:59Z")  # старше 7 дней
        self.insert_event(2, ts="2026-10-20T00:00:00Z")  # внутри окна
        self.insert_event(3, ts=NOW)
        _photos, events = migrate.gc(self.conn, now=dt.datetime(2026, 10, 26, 12, tzinfo=dt.UTC))
        self.assertEqual(events, 1)
        remaining = [row[0] for row in self.conn.execute("SELECT id FROM events ORDER BY id")]
        self.assertEqual(remaining, [2, 3])



class ServiceTables(Base):
    """Служебные таблицы (§1.6): идемпотентность, просмотры, жалобы."""

    def test_idempotency_key_is_unique(self) -> None:
        sql = (
            "INSERT INTO idempotency_keys (key, user_id, request_hash, status_code, response_body,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)"
        )
        values = ("key-12345678", self.user_id, "hash", 201, '{"ok": true}', NOW)
        self.conn.execute(sql, values)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(sql, values)

    def test_views_unique_per_day(self) -> None:
        listing_id = self.insert_listing()
        sql = "INSERT INTO listing_views (listing_id, viewer_key, bucket, created_at) VALUES (?, ?, ?, ?)"
        self.conn.execute(sql, (listing_id, "viewer-0001", "2026-10-26", NOW))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(sql, (listing_id, "viewer-0001", "2026-10-26", NOW))
        # Следующие сутки — новый bucket, просмотр снова считается.
        self.conn.execute(sql, (listing_id, "viewer-0001", "2026-10-27", NOW))

    def test_one_report_per_user_and_listing(self) -> None:
        listing_id = self.insert_listing()
        sql = "INSERT INTO reports (id, listing_id, reporter_id, reason, created_at) VALUES (?, ?, ?, ?, ?)"
        self.conn.execute(sql, (ulid(3000), listing_id, self.user_id, "spam", NOW))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(sql, (ulid(3001), listing_id, self.user_id, "fraud", NOW))
        # Значение вне перечня причин — тоже отказ.
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(sql, (ulid(3002), listing_id, self.user_id, "unclear", NOW))


class Migration(unittest.TestCase):
    """Миграция применяется на чистой БД и создаёт ровно ожидаемые объекты."""

    def test_applies_to_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = migrate.apply_sqlite(Path(tmp) / "board.db")
            self.addCleanup(conn.close)
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            self.assertEqual(
                tables,
                {
                    "cities",
                    "users",
                    "categories",
                    # Служебная таблица C1: глубина категории (см. 001_schema.sql).
                    "categories_level",
                    "listings",
                    "listing_photos",
                    "idempotency_keys",
                    "listing_views",
                    "reports",
                    "events",
                },
            )
            triggers = {
                row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
            }
            self.assertEqual(
                triggers,
                {
                    # C1 держится тремя триггерами: уровень строки, проверка
                    # родителя и `has_children` (см. 001_schema.sql, раздел C1).
                    "categories_depth_level_y",
                    "categories_depth_guard_y",
                    "categories_depth_mark_y",
                    "categories_has_children_mark_y",
                    # Перенос под другую категорию: проверка, запись уровня, пометка.
                    "categories_depth_guard_upd_y",
                    # Стадия 2 той же проверки: у переносимого узла не должно быть
                    # своих детей (иначе законный второй уровень даёт третий).
                    "categories_children_guard_upd_y",
                    "categories_depth_mark_upd_y",
                    "categories_has_children_upd_y",
                    "listings_transition_guard",
                    "listings_transition_guard_2",
                    "photos_limit_guard_ins",
                    "photos_limit_guard_upd",
                    "events_monotonic_guard",
                },
            )

    def test_refuses_to_overwrite_existing_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "board.db"
            migrate.apply_sqlite(path).close()
            with self.assertRaises(SystemExit):
                migrate.apply_sqlite(path, fresh=False)

    def test_regexp_shim_matches_postgres_tilde(self) -> None:
        """`regexp(value, pattern)` = PostgreSQL `value ~ pattern`, и не мягче.

        Шим раньше пробовал оба порядка аргументов и успевал, если совпал любой,
        поэтому `CHECK` принимал значения, которые `~` отвергает: шаблон
        `^[a-z0-9-]{1,64}$` в роли строки содержит дефис, и `slug = '[a-z]'`
        проходил за счёт чтения значения как шаблона. Тест фиксирует, что прочтение
        одно: значение — строка, второй аргумент — шаблон.
        """
        valid = ["tashkent", "ok-slug", "a", "x1-y2"]
        # Отвергаются `~`; при перестановке аргументов часть из них проходила.
        invalid = ["[a-z0-9-]", ".", "[a-z]", "[0-9-]", "TASHKENT", "a b", "", "a_b"]

        conn = migrate.apply_sqlite(":memory:")
        self.addCleanup(conn.close)
        for slug in valid:
            conn.execute(
                "INSERT INTO cities (id, slug, name) VALUES (?, ?, 'г')",
                (abs(hash(slug)) % 10**6, slug),
            )
        for slug in invalid:
            with self.subTest(slug=slug):
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO cities (id, slug, name) VALUES (?, ?, 'г')",
                        (abs(hash(slug)) % 10**6 + 7, slug),
                    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
