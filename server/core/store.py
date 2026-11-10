"""Чтение ленты и карточек из БД — проекции контракта `openapi.yaml`.

Почему это отдельный модуль, а не SQL внутри обработчиков: проекция `ListingCard`
обязана **не содержать** `description`, `photos` и `stats` (схема это запрещает:
`additionalProperties: false`). Одна функция на проекцию — одно место, где это
можно нарушить, и его видно.
"""
from __future__ import annotations

import base64
import json
import sqlite3

# Публичная проекция автора: `telegram_id` здесь нет и не появится (U1, E3-1).
CARD_COLUMNS = """
    l.id, l.title, l.price, l.price_negotiable, l.currency, l.condition,
    l.status, l.created_at, l.updated_at,
    l.category_id, l.city_id,
    c.slug AS category_slug, c.name AS category_name, c.parent_id AS category_parent_id,
    ci.slug AS city_slug, ci.name AS city_name,
    u.display_name AS seller_name, u.avatar_url AS seller_avatar, u.created_at AS seller_since
"""

CARD_JOINS = """
    FROM listings l
    JOIN categories c ON c.id = l.category_id
    JOIN cities     ci ON ci.id = l.city_id
    JOIN users      u ON u.id = l.author_id
"""


def _category(row: sqlite3.Row) -> dict:
    return {
        "id": row["category_id"],
        "slug": row["category_slug"],
        "name": row["category_name"],
        "parentId": row["category_parent_id"],
    }


def _city(row: sqlite3.Row) -> dict:
    return {"id": row["city_id"], "slug": row["city_slug"], "name": row["city_name"]}


def _seller(row: sqlite3.Row) -> dict:
    return {
        "displayName": row["seller_name"] or "",
        "avatarUrl": row["seller_avatar"],
        "memberSince": row["seller_since"],
    }


def _cover(row: sqlite3.Row, public_base: str) -> dict | None:
    """Первое фото в размере ленты. `null` — законное значение (плейсхолдер, E1-S2)."""
    if not row["cover_path"]:
        return None
    return {
        "url": f"{public_base}/{row['cover_path']}",
        "width": row["cover_width"],
        "height": row["cover_height"],
    }


def _photos(conn: sqlite3.Connection, listing_id: str, public_base: str) -> list[dict]:
    rows = conn.execute(
        "SELECT path, width, height FROM listing_photos "
        "WHERE listing_id = ? ORDER BY position",
        (listing_id,),
    ).fetchall()
    return [
        {"url": f"{public_base}/{r['path']}", "width": r["width"], "height": r["height"]}
        for r in rows
    ]


def _cover_cols() -> str:
    """Первое фото по позиции — подзапросом, чтобы не терять объявления без фото."""
    return """
        (SELECT p.path   FROM listing_photos p WHERE p.listing_id = l.id
          ORDER BY p.position LIMIT 1) AS cover_path,
        (SELECT p.width  FROM listing_photos p WHERE p.listing_id = l.id
          ORDER BY p.position LIMIT 1) AS cover_width,
        (SELECT p.height FROM listing_photos p WHERE p.listing_id = l.id
          ORDER BY p.position LIMIT 1) AS cover_height,
        (SELECT count(*) FROM listing_photos p WHERE p.listing_id = l.id) AS photo_count
    """


COVER_COLUMNS = _cover_cols()


def to_card(row: sqlite3.Row, public_base: str) -> dict:
    """`ListingCard` — урезанная проекция для ленты."""
    return {
        "id": row["id"],
        "title": row["title"],
        "price": row["price"],
        "priceNegotiable": bool(row["price_negotiable"]),
        "currency": row["currency"],
        "condition": row["condition"],
        "category": _category(row),
        "city": _city(row),
        "cover": _cover(row, public_base),
        "photoCount": row["photo_count"],
        "status": row["status"],
        "seller": _seller(row),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "url": f"{public_base}/listing/{row['id']}",
    }


def to_listing(conn: sqlite3.Connection, row: sqlite3.Row, public_base: str) -> dict:
    """`Listing` — полная карточка (`E2`)."""
    photos = _photos(conn, row["id"], public_base)
    return {
        "id": row["id"],
        "title": row["title"],
        "price": row["price"],
        "priceNegotiable": bool(row["price_negotiable"]),
        "currency": row["currency"],
        "condition": row["condition"],
        "description": row["description"],
        "category": _category(row),
        "city": _city(row),
        "photos": photos,
        "cover": photos[0] if photos else None,
        "photoCount": max(1, len(photos)),
        "status": row["status"],
        "seller": _seller(row),
        "stats": {"views": row["views_count"], "contacts": row["contacts_count"]},
        "rejectionReason": row["rejection_reason"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "url": f"{public_base}/listing/{row['id']}",
    }


def to_pending(row: sqlite3.Row, public_base: str) -> dict:
    """Строка очереди модератора (`listModerationQueue`, N4).

    Сознательно **не** `Listing` и **не** `ListingCard`: модератору нужны телефон
    (в виде признака «есть/нет», а не значения — U2), автор и картинки, но не нужны
    счётчики и `seller` как публичная проекция. Отдельный DTO не даёт протащить
    `phone_enc` в ленту «по аналогии».
    """
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "price": row["price"],
        "priceNegotiable": bool(row["price_negotiable"]),
        "currency": row["currency"],
        "condition": row["condition"],
        "category": _category(row),
        "city": _city(row),
        "author": {"displayName": row["seller_name"] or ""},
        "contactMethod": row["contact_method"],
        # Признак, а не номер: модератору достаточно «заявлен телефон» (U2).
        "phoneDeclared": row["phone_enc"] is not None,
        "photos": [{"url": f"{public_base}/{row['cover_path']}", "width": row["cover_width"],
                    "height": row["cover_height"]}] if row["cover_path"] else [],
        "createdAt": row["created_at"],
        "url": f"{public_base}/listing/{row['id']}",
    }


def my_listing_to_listing(conn: sqlite3.Connection, row: sqlite3.Row, public_base: str) -> dict:
    """Полная карточка из строки «своего списка» (`E6-3` — предзаполнение формы)."""
    return to_listing(conn, row, public_base)


def encode_cursor(created_at: str, listing_id: str) -> str:
    """Курсор — base64 от `{createdAt, id}`; клиенту не нужно знать его устройство."""
    raw = json.dumps({"createdAt": created_at, "id": listing_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """Обратное преобразование. Кривой курсор — `ValueError` (API ответит `400`)."""
    padded = cursor + "=" * (-len(cursor) % 4)
    data = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    created_at, listing_id = data["createdAt"], data["id"]
    if not isinstance(created_at, str) or not isinstance(listing_id, str):
        raise ValueError("cursor: неверные типы")
    return created_at, listing_id
