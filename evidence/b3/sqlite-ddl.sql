-- СГЕНЕРИРОВАНО server/db/dialect.py из 001_schema.sql — НЕ ПРАВИТЬ.
-- Правки вносятся в PostgreSQL-схему; этот файл пересоздаётся `migrate.py`.
-- Board Core — схема PostgreSQL (блок b3). Источник: server/DATA-MODEL.md §1.1–1.6.
--
-- Целевая СУБД — PostgreSQL. Применяется на чистую БД:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f server/db/001_schema.sql
--
-- Приёмка b3 в этом окружении идёт на SQLite через `python3 server/db/migrate.py`:
-- генератор переводит **именно этот файл** (а не параллельную «упрощённую» схему)
-- и проверяет инварианты на реальной БД. Поэтому здесь нет партиционирования,
-- exclusion-констрейнтов и всего, чему нет эквивалента.
--
-- Все timestamptz присваиваются приложением (никогда now() в DEFAULT): строка и
-- событие обязаны иметь один и тот же момент, иначе `since` и Last-Event-ID разъедутся.
-- ─────────────────────────── 1.3. cities ───────────────────────────
-- Раньше users: на неё ссылается default_city_id.
CREATE TABLE cities (  id         integer PRIMARY KEY,
  slug       text    NOT NULL UNIQUE CHECK (regexp(slug, '^[a-z0-9-]{1,64}$')),
  name       text    NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sort_order integer NOT NULL DEFAULT 0
);
-- ─────────────────────────── 1.1. users ───────────────────────────
-- U2: только шифр, ключ вне БД
CREATE TABLE users (  id              text    PRIMARY KEY CHECK (regexp(id, '^[0-9A-HJKMNP-TV-Z]{26}$')),
  telegram_id     integer      NOT NULL UNIQUE,
  display_name    text        NOT NULL DEFAULT ('') CHECK (length(display_name) <= 64),
  avatar_url      text,
  default_city_id integer     REFERENCES cities (id) ON DELETE SET NULL,
  phone_enc       blob,
  created_at      text NOT NULL,
  last_seen_at    text
);
-- ─────────────────────────── 1.2. categories ───────────────────────────
CREATE TABLE categories (  id         integer PRIMARY KEY,
  slug       text    NOT NULL UNIQUE CHECK (regexp(slug, '^[a-z0-9-]{1,64}$')),
  name       text    NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  parent_id  integer REFERENCES categories (id) ON DELETE RESTRICT,
  sort_order integer NOT NULL DEFAULT 0,
  CONSTRAINT c1_not_self CHECK (parent_id IS NULL OR parent_id <> id)
);
CREATE TRIGGER categories_depth_guard_ins BEFORE INSERT ON categories
BEGIN
  -- условие в теле: в триггерном WHEN SQLite не выполняет часть
  -- WHERE коррелированного подзапроса (проверено на 3.45.1)
  SELECT   RAISE(ABORT, 'C1: категория глубже 2 уровней (parent %)') WHERE NEW.parent_id IN (SELECT id FROM categories)
      AND EXISTS (SELECT 1 FROM categories WHERE parent_id IS NOT NULL);
END;
CREATE TRIGGER categories_depth_guard_upd BEFORE UPDATE ON categories
WHEN ((OLD.parent_id IS NOT NEW.parent_id))
BEGIN
  -- условие в теле: в триггерном WHEN SQLite не выполняет часть
  -- WHERE коррелированного подзапроса (проверено на 3.45.1)
  SELECT   RAISE(ABORT, 'C1: категория глубже 2 уровней (parent %)') WHERE NEW.parent_id IN (SELECT id FROM categories)
      AND EXISTS (SELECT 1 FROM categories WHERE parent_id IS NOT NULL);
END;
-- ─────────────────────────── 1.4. listings ───────────────────────────
-- id — ULID: лексикографический порядок совпадает с хронологическим, поэтому
-- «сначала новые» (E1-B1) и keyset-пагинация сводятся к сравнению text.
-- L1: цена либо > 0, либо «договорная»; «без цены, но пофиксили» — невозможно.
-- Границы совпадают с ListingCreate: иначе 422 на API и 500 на БД разойдутся.
-- L2: отклонённое всегда с причиной (автор видит её в E6-1).
-- L3: активное всегда имеет published_at — по нему фильтр `since` (R-3).
-- D4: телефон обязателен при contact_method = phone и не хранится при telegram (U2).
CREATE TABLE listings (  id               text    PRIMARY KEY CHECK (regexp(id, '^[0-9A-HJKMNP-TV-Z]{26}$')),
  author_id        text    NOT NULL REFERENCES users (id),
  title            text        NOT NULL,
  description      text        NOT NULL,
  price            integer,
  price_negotiable integer     NOT NULL DEFAULT 0,
  currency         text        NOT NULL CHECK (currency IN ('UZS', 'USD')),
  condition        text        NOT NULL CHECK (condition IN ('new', 'used')),
  category_id      integer     NOT NULL REFERENCES categories (id),
  city_id          integer     NOT NULL REFERENCES cities (id),
  contact_method   text        NOT NULL CHECK (contact_method IN ('telegram', 'phone')),
  phone_enc        blob,
  status           text        NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'active', 'rejected', 'archived')),
  rejection_reason text,
  views_count      integer     NOT NULL DEFAULT 0 CHECK (views_count    >= 0),
  contacts_count   integer     NOT NULL DEFAULT 0 CHECK (contacts_count >= 0),
  created_at       text NOT NULL,
  updated_at       text NOT NULL,
  published_at     text,

  CONSTRAINT l1_price CHECK (
    (price IS NULL AND price_negotiable) OR (price IS NOT NULL AND price > 0)
  ),

  CONSTRAINT l_title       CHECK (length(title) BETWEEN 8 AND 80 AND regexp(title, '[^0-9]')),
  CONSTRAINT l_description CHECK (length(description) BETWEEN 10 AND 2000),

  CONSTRAINT l2_rejection CHECK (
    status <> 'rejected' OR (rejection_reason IS NOT NULL AND length(trim(rejection_reason)) > 0)
  ),

  CONSTRAINT l3_published CHECK (status <> 'active' OR published_at IS NOT NULL),

  CONSTRAINT l_phone_by_method CHECK (
    contact_method = 'telegram' OR (contact_method = 'phone' AND phone_enc IS NOT NULL)
  )
);



CREATE INDEX listings_feed        ON listings (created_at DESC, id DESC) WHERE status = 'active';

CREATE INDEX listings_by_category ON listings (category_id, created_at DESC) WHERE status = 'active';

CREATE INDEX listings_by_city     ON listings (city_id, created_at DESC)     WHERE status = 'active';


CREATE INDEX listings_author_open ON listings (author_id) WHERE status IN ('pending', 'active');


CREATE INDEX listings_since       ON listings (published_at) WHERE status = 'active';
-- (SQLite) пропущен GIN-индекс поиска: колонки search_tsv нет, поиск через LIKE (002_sqlite_search.sql);
CREATE TRIGGER listings_transition_guard BEFORE UPDATE ON listings
WHEN (NEW.status IS NOT OLD.status
      AND NOT (
           (OLD.status = 'pending'  AND NEW.status IN ('active', 'rejected'))
        OR (OLD.status = 'active'   AND NEW.status = 'archived')
        OR (OLD.status = 'rejected' AND NEW.status IN ('pending', 'archived'))
        OR (OLD.status = 'archived' AND NEW.status = 'pending')
      ))
BEGIN
  SELECT RAISE(ABORT, 'L5: недопустимый переход % -> % (id %)');
END;
CREATE TRIGGER listings_transition_guard_2 BEFORE UPDATE ON listings
WHEN (NOT (NEW.status IS NOT OLD.status
      AND NOT (
           (OLD.status = 'pending'  AND NEW.status IN ('active', 'rejected'))
        OR (OLD.status = 'active'   AND NEW.status = 'archived')
        OR (OLD.status = 'rejected' AND NEW.status IN ('pending', 'archived'))
        OR (OLD.status = 'archived' AND NEW.status = 'pending')
      )))
BEGIN
  UPDATE listings SET published_at = NEW.updated_at
   WHERE id = NEW.id
     AND NEW.status = 'active' AND NEW.status IS NOT OLD.status
     AND published_at IS NULL;
END;
-- ─────────────────────────── 1.5. listing_photos ───────────────────────────
CREATE TABLE listing_photos (  id          text    PRIMARY KEY CHECK (regexp(id, '^[0-9A-HJKMNP-TV-Z]{26}$')),
  listing_id  text    REFERENCES listings (id) ON DELETE CASCADE,
  uploader_id text    NOT NULL REFERENCES users (id),
  path        text        NOT NULL CHECK (length(path) BETWEEN 1 AND 255),
  width       integer     NOT NULL CHECK (width  > 0),
  height      integer     NOT NULL CHECK (height > 0),
  bytes       integer     NOT NULL CHECK (bytes  > 0),
  position    integer    NOT NULL CHECK (position BETWEEN 1 AND 10),
  created_at  text NOT NULL
);




CREATE UNIQUE INDEX photos_position ON listing_photos (listing_id, position) WHERE listing_id IS NOT NULL;


CREATE INDEX photos_unbound ON listing_photos (created_at) WHERE listing_id IS NULL;
CREATE TRIGGER photos_limit_guard_ins BEFORE INSERT ON listing_photos
BEGIN
  -- условие в теле: в триггерном WHEN SQLite не выполняет часть
  -- WHERE коррелированного подзапроса (проверено на 3.45.1)
  SELECT   RAISE(ABORT, 'P2: у объявления % уже 10 фото') WHERE ((SELECT count(*) FROM listing_photos
            WHERE listing_id = NEW.listing_id AND id <> NEW.id) >= 10) AND NEW.id <> -1;
END;
CREATE TRIGGER photos_limit_guard_upd BEFORE UPDATE ON listing_photos
WHEN ((OLD.listing_id IS NOT NEW.listing_id OR OLD.position IS NOT NEW.position))
BEGIN
  -- условие в теле: в триггерном WHEN SQLite не выполняет часть
  -- WHERE коррелированного подзапроса (проверено на 3.45.1)
  SELECT   RAISE(ABORT, 'P2: у объявления % уже 10 фото') WHERE ((SELECT count(*) FROM listing_photos
            WHERE listing_id = NEW.listing_id AND id <> NEW.id) >= 10) AND NEW.id <> -1;
END;
-- ─────────────────────────── 1.6. служебные таблицы ───────────────────────────
-- E4-S3: повтор с тем же ключом и тем же телом возвращает сохранённый ответ,
-- с тем же ключом и другим телом — 409 (сравнение request_hash).
CREATE TABLE idempotency_keys (  key           text        PRIMARY KEY CHECK (length(key) BETWEEN 8 AND 128),
  user_id       text    REFERENCES users (id) ON DELETE CASCADE,
  request_hash  text        NOT NULL,
  status_code   integer     NOT NULL,
  response_body text       NOT NULL,
  created_at    text NOT NULL
);

CREATE INDEX idempotency_ttl ON idempotency_keys (created_at);
-- E6-2: зритель видит просмотр один раз в сутки на объявление, счётчик не растёт от F5.
-- viewer_key — хеш от (telegram_id | ip+ua): сырой ip не храним.
CREATE TABLE listing_views (  listing_id text    NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
  viewer_key text        NOT NULL CHECK (length(viewer_key) BETWEEN 8 AND 128),
  bucket     date        NOT NULL,
  created_at text NOT NULL,
  PRIMARY KEY (listing_id, viewer_key, bucket)
);
-- E2-6: одна жалоба на объявление от одного пользователя (UNIQUE), а не «сколько нажал».
CREATE TABLE reports (  id          text    PRIMARY KEY CHECK (regexp(id, '^[0-9A-HJKMNP-TV-Z]{26}$')),
  listing_id  text    NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
  reporter_id text    NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  reason      text        NOT NULL
                CHECK (reason IN ('spam', 'fraud', 'forbidden', 'wrong_category', 'other')),
  comment     text        CHECK (comment IS NULL OR length(comment) <= 500),
  created_at  text NOT NULL,
  resolved_at text,
  UNIQUE (listing_id, reporter_id)
);
-- ─────────────────────────── 2. events ───────────────────────────
-- Кадр хранится готовым JSON: собрать проекцию «на момент события» из текущих таблиц
-- нельзя (цена уже другая, объявление ушло в архив), а досылка после разрыва обязана
-- отдать ровно пропущенное (E2). listing_id — без FK: событие переживает удаление строки.
CREATE TABLE events (  id         integer PRIMARY KEY CHECK (id >= 1),
  type       text        NOT NULL
               CHECK (type IN ('listing.created', 'listing.updated', 'listing.archived')),
  listing_id text    NOT NULL,
  ts         text NOT NULL,
  data       text       NOT NULL
);

CREATE INDEX events_ts    ON events (ts);

CREATE INDEX events_listing ON events (listing_id, id);
CREATE TRIGGER events_monotonic_guard BEFORE INSERT ON events
BEGIN
  -- условие в теле: в триггерном WHEN SQLite не выполняет часть
  -- WHERE коррелированного подзапроса (проверено на 3.45.1)
  SELECT   RAISE(ABORT, 'E2: id события должен расти (% <= %)') WHERE (EXISTS (SELECT 1 FROM events WHERE id >= NEW.id)) AND NEW.id <> -1;
END;
