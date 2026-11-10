"""Seed-данные Site Stub (`b6a`): справочники, пользователи, объявления, фото.

Почему отдельный модуль, а не SQL-файл: сид обязан проходить **настоящую схему**
(`b3`), а не «свою упрощённую». Поэтому каждая строка вставляется обычным `INSERT`,
и если сид нарушит L1/L2/L3 или C1 — упадёт миграция, а не стенд. Это заодно
регрессионный тест на сами данные: статусы, `published_at`, `rejection_reason`
проставлены так, как требует схема, а не «как получилось».

Данные детерминированы (никакого `random` по умолчанию): одинаковый `--seed` даёт
одинаковую БД, иначе скриншоты стенда не сравнить между запусками.

Использование::

    python3 server/stub/seed.py --db build/board.db          # 50 объявлений
    python3 server/stub/seed.py --db build/board.db --listings 200
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "db"))
sys.path.insert(0, str(HERE.parent))

import migrate  # noqa: E402

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

CITIES = [
    (1, "tashkent", "Ташкент"),
    (2, "samarkand", "Самарканд"),
    (3, "bukhara", "Бухара"),
    (4, "namangan", "Наманган"),
]

# Ровно 2 уровня (C1): родители с `parent_id = NULL`, дети ссылаются на родителя.
CATEGORIES = [
    (1, "electronics", "Электроника", None),
    (2, "phones", "Телефоны", 1),
    (3, "laptops", "Ноутбуки", 1),
    (4, "transport", "Транспорт", None),
    (5, "cars", "Автомобили", 4),
    (6, "bikes", "Велосипеды", 4),
    (7, "home", "Для дома", None),
    (8, "furniture", "Мебель", 7),
    (9, "appliances", "Техника для дома", 7),
    (10, "clothes", "Одежда", None),
]

USERS = [
    ("Анна", "1"),
    ("Бекзод", "2"),
    ("Дилноза", "3"),
    ("", "4"),            # пустое имя — легально: клиент покажет «Продавец» (Seller)
    ("Рустам", "5"),
]

TEMPLATES = {
    "phones": [
        ("Смартфон Samsung A54 128 ГБ", 2500000, "Состояние отличное, полный комплект, чек есть. "
                                                 "Ни разу не падал, стекло целое."),
        ("iPhone 13 128 ГБ, синий", 6800000, "Аккумулятор 89%, комплект полный. Работает без нареканий,"
                                             " продаю из-за смены на новую модель."),
        ("Xiaomi Redmi Note 12 5G", 1750000, "Телефон в идеальном состоянии, куплен полгода назад. "
                                             "В комплекте чехол и зарядка."),
        ("Смартфон Honor X8 6/128", 1490000, "Пользовался год, трещин и царапин нет. Отвечу на вопросы "
                                             "в любое время, могу показать при встрече."),
    ],
    "laptops": [
        ("Ноутбук Lenovo IdeaPad 3 15", 3900000, "Рабочий ноутбук, 8 ГБ оперативки, SSD на 512 ГБ. "
                                                 "Аккуратно использовался дома."),
        ("MacBook Air M1 8/256", 9200000, "Состояние нового, циклов заряда меньше двухсот. Родная "
                                          "коробка и зарядка в комплекте."),
        ("ASUS VivoBook 14, Ryzen 5", 4700000, "Ноутбук для работы и учёбы, экран без пятен. "
                                               "Проверка при встрече в любом районе."),
    ],
    "cars": [
        ("Нексия 3, 2019 год, 1.6", 95000000, "Пробег 120 тысяч, один хозяин, вся история обслуживания "
                                              "в сервисной книжке. Без ДТП."),
        ("Cobalt 2021, автомат", 125000000, "Состояние отличное, зимой не эксплуатировалась. "
                                            "Помогу с оформлением."),
        ("Spark 2017, газ-бензин", 62000000, "Машина на ходу, вложений не требует. Показываю по "
                                             "договорённости в удобное время."),
    ],
    "bikes": [
        ("Горный велосипед Trek 29", 3200000, "Рама алюминиевая, переключатели настроены. Хороший "
                                              "вариант для города и лёгкого бездорожья."),
        ("Складной велосипед 20 дюймов", 1450000, "Удобно возить в багажнике, шины новые. "
                                                  "Продаю, потому что переехал."),
    ],
    "furniture": [
        ("Диван-еврокнижка, серый", 4200000, "Раскладывается легко, механизм рабочий. Ткань чистая, "
                                             "без потёртостей."),
        ("Кухонный гарнитур 3 метра", 5600000, "Изготовлен на заказ, фасады без сколов. "
                                               "Отдам вместе с фурнитурой."),
        ("Стол письменный 120 см", 890000, "Простая и крепкая конструкция, влезет в любую комнату. "
                                           "Отвезу за небольшую доплату."),
    ],
    "appliances": [
        ("Стиральная машина LG 6 кг", 2400000, "Работает тихо, все режимы проверены. "
                                               "Осталась после переезда."),
        ("Холодильник Indesit двухкамерный", 3100000, "Морозит отлично, уплотнители целые. "
                                                      "Забирать самовывозом."),
    ],
    "clothes": [
        ("Куртка зимняя, размер 48", 750000, "Тёплая и почти не ношеная, без дефектов. "
                                             "Подойдёт на межсезонье и зиму."),
        ("Кроссовки Nike размер 42", 630000, "Оригинал, подошва без износа. "
                                             "Продаю, потому что не подошёл размер."),
    ],
}

CONDITIONS = ["used", "new"]
WEAR_NOTES = ["", " Небольшая потёртость на корпусе — на фото видно.", " Торг возможен."]

def ulid(moment: dt.datetime, salt: str) -> str:
    """ULID с заданным временем: `id` в схеме лексикографически сортируется по времени,
    поэтому сид не может выдать «старое» объявление с «новым» id."""
    millis = int(moment.timestamp() * 1000)
    noise = int.from_bytes(hashlib.sha256(salt.encode()).digest()[:10], "big")
    value = (millis << 80) | noise
    out = []
    for _ in range(26):
        out.append(ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(out))


def _iso(moment: dt.datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def _fake_phone_enc(telegram_id: str) -> bytes:
    """`phone_enc` в схеме — `bytea NOT NULL` при `contact_method='phone'` (U2).
    Настоящее шифрование — задача `b5`; сид кладёт непрозрачный дайджест, а не телефон,
    чтобы в БД стенда не оказалось открытых номеров."""
    return hashlib.sha256(f"seed-phone:{telegram_id}".encode()).digest()


def seed(conn: sqlite3.Connection, *, listings: int = 50, seed_value: int = 20261029,
         now: dt.datetime | None = None) -> dict:
    """Наполняет чистую БД. Возвращает счётчики — их печатает CLI и проверяют тесты."""
    rnd = random.Random(seed_value)
    now = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    conn.executemany("INSERT INTO cities (id, slug, name, sort_order) VALUES (?,?,?,?)",
                     [(cid, slug, name, cid) for cid, slug, name in CITIES])
    conn.executemany(
        "INSERT INTO categories (id, slug, name, parent_id, sort_order) VALUES (?,?,?,?,?)",
        [(cid, slug, name, parent, cid) for cid, slug, name, parent in CATEGORIES],
    )

    user_ids = []
    for index, (name, telegram) in enumerate(USERS, start=1):
        uid = ulid(now - dt.timedelta(days=200 - index), f"user-{index}")
        user_ids.append(uid)
        conn.execute(
            "INSERT INTO users (id, telegram_id, display_name, avatar_url, default_city_id,"
            " phone_enc, created_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?)",
            (uid, 100000 + int(telegram), name, None, 1, None,
             _iso(now - dt.timedelta(days=200 - index)), _iso(now)),
        )
    return _seed_listings(conn, rnd, now, listings, user_ids) | {"users": len(user_ids)}




def _seed_listings(conn: sqlite3.Connection, rnd: random.Random, now: dt.datetime,
                   listings: int, user_ids: list[str]) -> dict:
    """Объявления и фото. Статусы распределены так, чтобы лента была не «вся
    однородная»: `pending`/`rejected`/`archived` тоже присутствуют — иначе стенд
    не покажет разницу между публичной лентой и «Моими объявлениями»."""
    leaf_categories = [(cid, slug) for cid, slug, _name, parent in CATEGORIES if parent is not None]
    photo_count = 0
    statuses = {"active": 0, "pending": 0, "rejected": 0, "archived": 0}
    cycle = len(leaf_categories) * 4

    for i in range(listings):
        category_id, category_slug = leaf_categories[i % len(leaf_categories)]
        templates = TEMPLATES[category_slug]
        # Индекс берётся по модулю числа шаблонов СВОЕЙ категории: `cycle` считался
        # на общий цикл (7 листьев × 4 = 28), а шаблонов бывает меньше (bikes — 2),
        # и прямой индекс вылетал за границы списка.
        title, price, description = templates[((i % cycle) // len(leaf_categories)) % len(templates)]
        if i >= cycle:
            # Заголовки должны быть различимы в ленте: добавляем город-модификатор.
            title = f"{title} ({CITIES[i % len(CITIES)][2]})"
        # created_at растёт с i: «сначала новые» в ленте проверяемо.
        created_at = now - dt.timedelta(hours=(listings - i) * 3)
        uid = user_ids[i % len(user_ids)]

        status = "active"
        if i % 17 == 16:
            status = "pending"
        elif i % 23 == 22:
            status = "rejected"
        elif i % 19 == 18:
            status = "archived"
        statuses[status] += 1

        negotiable = i % 9 == 0
        price_value = None if negotiable else price + rnd.randint(0, 9) * 10000
        # L3: активное обязано иметь published_at. Снятое — тоже было опубликовано.
        published_at = _iso(created_at) if status in ("active", "archived") else None
        rejection = None
        if status == "rejected":
            # L2: отклонённое всегда с причиной, автор её видит (E6-1).
            rejection = "Укажите точные условия и цену: описание не соответствует правилам."

        listing_id = ulid(created_at, f"listing-{i}")
        conn.execute(
            "INSERT INTO listings (id, author_id, title, description, price, price_negotiable,"
            " currency, condition, category_id, city_id, contact_method, phone_enc, status,"
            " rejection_reason, views_count, contacts_count, created_at, updated_at,"
            " published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                listing_id, uid, title,
                description + WEAR_NOTES[i % len(WEAR_NOTES)],
                price_value, 1 if negotiable else 0,
                "UZS",
                CONDITIONS[i % len(CONDITIONS)],
                category_id,
                CITIES[i % len(CITIES)][0],
                "telegram" if i % 5 else "phone",
                None if i % 5 else _fake_phone_enc(str(i)),
                status, rejection,
                rnd.randint(0, 400), rnd.randint(0, 12),
                _iso(created_at), _iso(created_at), published_at,
            ),
        )

        for position in range(1, (i % 3) + 1):
            conn.execute(
                "INSERT INTO listing_photos (id, listing_id, uploader_id, path, width, height,"
                " bytes, position, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (ulid(created_at, f"photo-{i}-{position}"), listing_id, uid,
                 f"seed/{listing_id}-{position}.webp", 640, 480, 48_000 + position,
                 position, _iso(created_at)),
            )
            photo_count += 1

    conn.commit()
    return {"listings": listings, "photos": photo_count, "statuses": statuses}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed-данные Site Stub (b6a)")
    parser.add_argument("--db", required=True, help="путь к SQLite-БД (будет пересоздана)")
    parser.add_argument("--listings", type=int, default=50)
    parser.add_argument("--seed", type=int, default=20261029, help="зерно генератора")
    parser.add_argument("--json", action="store_true", help="напечатать счётчики как JSON")
    args = parser.parse_args(argv)

    conn = migrate.apply_sqlite(args.db, fresh=True)
    counts = seed(conn, listings=args.listings, seed_value=args.seed)
    if args.json:
        print(json.dumps(counts, ensure_ascii=False))
    else:
        print(f"{args.db}: {counts['listings']} объявлений, {counts['photos']} фото, "
              f"{counts['users']} пользователей; статусы {counts['statuses']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

