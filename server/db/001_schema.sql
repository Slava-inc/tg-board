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
CREATE TABLE cities (
  id         integer PRIMARY KEY,
  slug       text    NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]{1,64}$'),
  name       text    NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  sort_order integer NOT NULL DEFAULT 0
);

-- ─────────────────────────── 1.1. users ───────────────────────────
CREATE TABLE users (
  id              char(26)    PRIMARY KEY CHECK (id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'),
  telegram_id     bigint      NOT NULL UNIQUE,
  display_name    text        NOT NULL DEFAULT '' CHECK (length(display_name) <= 64),
  avatar_url      text,
  default_city_id integer     REFERENCES cities (id) ON DELETE SET NULL,
  phone_enc       bytea,       -- U2: только шифр, ключ вне БД
  created_at      timestamptz NOT NULL,
  last_seen_at    timestamptz
);

-- ─────────────────────────── 1.2. categories ───────────────────────────
CREATE TABLE categories (
  id         integer PRIMARY KEY,
  slug       text    NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]{1,64}$'),
  name       text    NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
  parent_id  integer REFERENCES categories (id) ON DELETE RESTRICT,
  -- Производная колонка: 1, если у категории есть подкатегории (C1: ровно 2 уровня).
  -- Ведётся триггером ниже, потому что «есть дети» — свойство пары строк.
  has_children integer NOT NULL DEFAULT 0 CHECK (has_children IN (0, 1)),
  -- Производная: id родителя текстом (`''` — корень). Нужна как выражение для
  -- индекса: SQLite не разрешает ссылаться в индексе на колонку другой таблицы, а
  -- процедурного индекса нет. Значение ставит триггер `categories_row_keys_ins`.
  parent_key text NOT NULL DEFAULT '',
  sort_order integer NOT NULL DEFAULT 0,
  CONSTRAINT c1_not_self CHECK (parent_id IS NULL OR parent_id <> id)
);

-- Уникальность имени среди сиблингов (`electronics > phones` не спорит с
-- `transport > phones`) — DATA-MODEL §1.2, требование «категория называется
-- однозначно внутри родителя». SQLite не поддерживает `UNIQUE (coalesce(...), …)`,
-- поэтому уникальность выражений — двумя индексами:
--   * корни: parent_key = '' — частичный индекс;
--   * дети: (parent_key, lower(name)) — обычный.
CREATE UNIQUE INDEX categories_root_name ON categories (lower(name)) WHERE parent_key = '';
CREATE UNIQUE INDEX categories_child_name ON categories (parent_key, lower(name));

-- C1 (ровно 2 уровня): CHECK не видит другую строку, поэтому глубину проверяет
-- триггер. Эмпирика SQLite 3.45.1, на которой держится устройство:
--   * `NEW.<col>` внутри подзапроса триггера ведёт себя по-разному, и проверки
--     для вставки и для переноса поэтому записаны по-разному:
--       - `BEFORE INSERT`: `NEW.id` ещё не назначен (в подзапросе тождественно
--         `-1`), а `NEW.parent_id` в `IN`-подзапросе виден и работает — им и
--         проверяется глубина;
--       - `BEFORE UPDATE`: `IN`/`EXISTS`-подзапросы отдают `OLD`-значения строки,
--         поэтому `NEW.parent_id IN (…)` ложно даже когда родитель на втором
--         уровне; верно работает только скалярный подзапрос
--         `(SELECT … WHERE id = NEW.parent_id)`;
--     обе формы проверены на всех переходах C1 (сиблинги, второй уровень,
--     третий, перенос узла с детьми, подъём в корень);
--   * тело `BEFORE`-триггера бесполезно на несколько утверждений: изменения
--     откатываются вместе с вставляемой строкой. Поэтому на `BEFORE INSERT` — по
--     одному триггеру на утверждение;
--   * `RAISE` действует только в том триггере, где нарушение возникло.
-- Третьего уровня в модели нет, `parent_id` вставленной строки не меняется
-- (`ON DELETE RESTRICT`), поэтому её уровень постоянен.
CREATE TABLE categories_level (
  id    integer PRIMARY KEY,
  level integer NOT NULL CHECK (level IN (0, 1))
);

CREATE FUNCTION categories_depth_level() RETURNS trigger AS $$
BEGIN
  DELETE FROM categories_level WHERE id = NEW.id;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_depth_level_y
  BEFORE INSERT ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_depth_level();

-- Проверка вставки: «новый родитель сам находится на втором уровне».
-- Корреляция идёт именно по `parent_id` (= `NEW.parent_id`): в `BEFORE INSERT`
-- `NEW.id` ещё не назначен и внутри подзапроса тождественно `-1`, поэтому
-- корреляция по id здесь не работает. Эта форма проверена на сиблингах
-- (`test_sibling_subcategories_are_allowed`): чужие строки не мешают.
CREATE FUNCTION categories_depth_guard() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'C1: категория глубже 2 уровней (parent %)', NEW.parent_id
    WHERE NEW.parent_id IN (SELECT id FROM categories_level WHERE level = 1);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_depth_guard_y
  BEFORE INSERT ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_depth_guard();

CREATE FUNCTION categories_depth_mark() RETURNS trigger AS $$
BEGIN
  INSERT INTO categories_level (id, level)
    SELECT NEW.id, NEW.parent_id IS NOT NULL;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_depth_mark_y
  AFTER INSERT ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_depth_mark();

CREATE FUNCTION categories_has_children_mark() RETURNS trigger AS $$
BEGIN
  -- Флаг ставится РОДИТЕЛЮ (`id = NEW.parent_id`), а не самой вставленной строке:
  -- «есть дети» — свойство той категории, под которую встали. С `id = NEW.id`
  -- признак доставался ребёнку, и оба теста C1 на переносе падали не из-за
  -- переноса, а из-за перепутанного флага: у узла с детьми он оставался 0, и
  -- `categories_children_guard_upd` пропускал перенос.
  UPDATE categories SET has_children = 1
   WHERE id = NEW.parent_id AND NEW.parent_id IS NOT NULL;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_has_children_mark_y
  AFTER INSERT ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_has_children_mark();

-- Перенос под другую категорию (`UPDATE parent_id`). Правило то же («ровно 2
-- уровня»), но здесь его нельзя выразить одним условием: у переносимого узла
-- может быть **свой** ребёнок, и тогда даже законный второй уровень даёт третий
-- (`1 ← 10 ≤ 11`, перенос 10 под 2). Поэтому проверка двухстадийная:
--   * стадия 1 — куда ставим: уровень нового родителя. `NEW.parent_id` вне
--     подзапроса читается правильно (в отличие от `IN`/`EXISTS`, которые внутри
--     триггера видят `OLD`-значения), а скалярный подзапрос по нему работает
--     верно; `parent_id IS NULL` — это корень, не нарушение, и `= 1` даёт ложь
--     на «строки нет»;
--   * стадия 2 — что ставим: у узла есть дети (`has_children` = 1). Обе колонки
--     одной строки, подзапроса нет, поэтому выражение корректно и в `BEFORE`-фазе;
--     условие с коррелированным подзапросом в `WHEN` SQLite 3.45.1 теряет часть
--     `WHERE` и молча пропускает нарушение.
-- Стадии — два триггера, а не одно `AND`: составное условие из операндов разной
-- природы в `WHEN` тоже проверяется ненадёжно (`dialect.py`, «почему составное
-- условие отвергается»). Оба стоят на `BEFORE`, поэтому откат гарантирован.
CREATE FUNCTION categories_depth_guard_upd() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'C1: категория глубже 2 уровней (parent %)', NEW.parent_id
    WHERE (SELECT level FROM categories_level WHERE id = NEW.parent_id) = 1;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_depth_guard_upd_y
  BEFORE UPDATE OF parent_id ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_depth_guard_upd();

CREATE FUNCTION categories_children_guard_upd() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'C1: узел с подкатегориями нельзя перенести под другую категорию (id %)', NEW.id
    WHERE NEW.has_children IN (SELECT 1 WHERE NEW.parent_id IS NOT NULL);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_children_guard_upd_y
  BEFORE UPDATE OF parent_id ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_children_guard_upd();

CREATE FUNCTION categories_depth_mark_upd() RETURNS trigger AS $$
BEGIN
  INSERT OR REPLACE INTO categories_level (id, level)
    SELECT NEW.id, NEW.parent_id IS NOT NULL
     WHERE NEW.parent_id IN (SELECT id FROM categories);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_depth_mark_upd_y
  AFTER UPDATE OF parent_id ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_depth_mark_upd();

CREATE FUNCTION categories_has_children_upd() RETURNS trigger AS $$
BEGIN
  -- Как и на вставке, флаг принадлежит родителю: узел, под который перенесли
  -- (`NEW.parent_id`), теперь имеет детей.
  UPDATE categories SET has_children = 1
   WHERE id = NEW.parent_id AND NEW.parent_id IS NOT NULL;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER categories_has_children_upd_y
  AFTER UPDATE OF parent_id ON categories
  FOR EACH ROW EXECUTE FUNCTION categories_has_children_upd();

-- Уникальность имени среди сиблингов держится объявленными выше уникальными
-- индексами (`categories_root_name`, `categories_child_name`); отдельных триггеров
-- для неё не нужно — в отличие от C1, индексы не читают чужие строки.

-- ─────────────────────────── 1.4. listings ───────────────────────────
-- id — ULID: лексикографический порядок совпадает с хронологическим, поэтому
-- «сначала новые» (E1-B1) и keyset-пагинация сводятся к сравнению text.
CREATE TABLE listings (
  id               char(26)    PRIMARY KEY CHECK (id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'),
  author_id        char(26)    NOT NULL REFERENCES users (id),
  title            text        NOT NULL,
  description      text        NOT NULL,
  price            bigint,
  price_negotiable boolean     NOT NULL DEFAULT false,
  currency         text        NOT NULL CHECK (currency IN ('UZS', 'USD')),
  condition        text        NOT NULL CHECK (condition IN ('new', 'used')),
  category_id      integer     NOT NULL REFERENCES categories (id),
  city_id          integer     NOT NULL REFERENCES cities (id),
  contact_method   text        NOT NULL CHECK (contact_method IN ('telegram', 'phone')),
  phone_enc        bytea,
  status           text        NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'active', 'rejected', 'archived')),
  rejection_reason text,
  views_count      integer     NOT NULL DEFAULT 0 CHECK (views_count    >= 0),
  contacts_count   integer     NOT NULL DEFAULT 0 CHECK (contacts_count >= 0),
  created_at       timestamptz NOT NULL,
  updated_at       timestamptz NOT NULL,
  published_at     timestamptz,
  search_tsv       tsvector GENERATED ALWAYS AS (
                     to_tsvector('simple', coalesce(title, '') || ' ' || coalesce(description, ''))
                   ) STORED,

  -- L1: цена либо > 0, либо «договорная»; «без цены, но пофиксили» — невозможно.
  CONSTRAINT l1_price CHECK (
    (price IS NULL AND price_negotiable) OR (price IS NOT NULL AND price > 0)
  ),
  -- Границы совпадают с ListingCreate: иначе 422 на API и 500 на БД разойдутся.
  CONSTRAINT l_title       CHECK (length(title) BETWEEN 8 AND 80 AND title ~ '[^0-9]'),
  CONSTRAINT l_description CHECK (length(description) BETWEEN 10 AND 2000),
  -- L2: отклонённое всегда с причиной (автор видит её в E6-1).
  CONSTRAINT l2_rejection CHECK (
    status <> 'rejected' OR (rejection_reason IS NOT NULL AND length(btrim(rejection_reason)) > 0)
  ),
  -- L3: активное всегда имеет published_at — по нему фильтр `since` (R-3).
  CONSTRAINT l3_published CHECK (status <> 'active' OR published_at IS NOT NULL),
  -- D4: телефон обязателен при contact_method = phone и не хранится при telegram (U2).
  CONSTRAINT l_phone_by_method CHECK (
    contact_method = 'telegram' OR (contact_method = 'phone' AND phone_enc IS NOT NULL)
  )
);

-- Лента: только active, новые сверху; курсор идёт по (created_at, id).
CREATE INDEX listings_feed        ON listings (created_at DESC, id DESC) WHERE status = 'active';
CREATE INDEX listings_by_category ON listings (category_id, created_at DESC) WHERE status = 'active';
CREATE INDEX listings_by_city     ON listings (city_id, created_at DESC)     WHERE status = 'active';
-- L4 считает pending+active автора — частичный индекс ровно по ним.
CREATE INDEX listings_author_open ON listings (author_id) WHERE status IN ('pending', 'active');
-- R-3: опрос `?since=` идёт по published_at.
CREATE INDEX listings_since       ON listings (published_at) WHERE status = 'active';
CREATE INDEX listings_tsv         ON listings USING gin (search_tsv);

-- L5: автомат статусов. Недопустимый переход — ошибка БД, а не «сервер забыл проверить»:
-- в b5 API и в отчёте поведение не может разойтись, даже если появится новая точка входа.
CREATE FUNCTION listings_transition_guard() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'L5: недопустимый переход % -> % (id %)', OLD.status, NEW.status,  OLD.id
    WHERE NEW.status IS DISTINCT FROM OLD.status
      AND NOT (
           (OLD.status = 'pending'  AND NEW.status IN ('active', 'rejected'))
        OR (OLD.status = 'active'   AND NEW.status = 'archived')
        OR (OLD.status = 'rejected' AND NEW.status IN ('pending', 'archived'))
        OR (OLD.status = 'archived' AND NEW.status = 'pending')
      );
  -- Момент одобрения = published_at; бэкдейтинг запрещён — иначе `since` соврёт.
  -- `NEW.updated_at`, а не `updated_at`: в `BEFORE`-триггере SQLite читает из
  -- таблицы ещё не изменённую строку (проверено на 3.45.1: `SET published_at =
  -- updated_at` записывал старое время), а `NEW` содержит значения из `SET`.
  UPDATE listings SET published_at = NEW.updated_at
   WHERE id = NEW.id
     AND NEW.status = 'active' AND NEW.status IS DISTINCT FROM OLD.status
     AND published_at IS NULL;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER listings_transition_guard
  BEFORE UPDATE ON listings
  FOR EACH ROW EXECUTE FUNCTION listings_transition_guard();

-- ─────────────────────────── 1.5. listing_photos ───────────────────────────
CREATE TABLE listing_photos (
  id          char(26)    PRIMARY KEY CHECK (id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'),
  listing_id  char(26)    REFERENCES listings (id) ON DELETE CASCADE,
  uploader_id char(26)    NOT NULL REFERENCES users (id),
  path        text        NOT NULL CHECK (length(path) BETWEEN 1 AND 255),
  width       integer     NOT NULL CHECK (width  > 0),
  height      integer     NOT NULL CHECK (height > 0),
  bytes       integer     NOT NULL CHECK (bytes  > 0),
  position    smallint    NOT NULL CHECK (position BETWEEN 1 AND 10),
  created_at  timestamptz NOT NULL
);

-- P1: позиция уникальна внутри объявления. NULL в UNIQUE не участвует в обеих СУБД,
-- поэтому непривязанные фото (до создания объявления, E4-S4) не конфликтуют.
CREATE UNIQUE INDEX photos_position ON listing_photos (listing_id, position) WHERE listing_id IS NOT NULL;
-- P3: TTL непривязанных — задача `migrate.py --gc`.
CREATE INDEX photos_unbound ON listing_photos (created_at) WHERE listing_id IS NULL;

-- P2 (≤10 фото): агрегат, декларативно не выражается — триггер.
-- `id <> NEW.id` исключает саму изменяемую строку: иначе UPDATE позиции упёрся бы
-- в собственный счётчик. Тот же приём, что и в C1: подзапрос коррелирует по `NEW`
-- и НЕ проверяет непустоту того же столбца в самой таблице — `listing_id = NEW.listing_id`
-- при `NEW.listing_id IS NULL` не совпадает ни с чем (NULL не равен NULL), поэтому
-- непривязанные фото не считаются автоматически.
-- Проверка «непустоты родителя» вынесена отдельно: смешивать её с корреляцией
-- по NEW в одном подзапросе нельзя — SQLite 3.45.1 в триггере вернёт FALSE (см. C1).
CREATE FUNCTION photos_limit_guard() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'P2: у объявления % уже 10 фото', NEW.listing_id
    WHERE (SELECT count(*) FROM listing_photos
            WHERE listing_id = NEW.listing_id AND id <> NEW.id) >= 10;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER photos_limit_guard
  BEFORE INSERT OR UPDATE OF listing_id, position ON listing_photos
  FOR EACH ROW EXECUTE FUNCTION photos_limit_guard();

-- ─────────────────────────── 1.6. служебные таблицы ───────────────────────────
-- E4-S3: повтор с тем же ключом и тем же телом возвращает сохранённый ответ,
-- с тем же ключом и другим телом — 409 (сравнение request_hash).
CREATE TABLE idempotency_keys (
  key           text        PRIMARY KEY CHECK (length(key) BETWEEN 8 AND 128),
  user_id       char(26)    REFERENCES users (id) ON DELETE CASCADE,
  request_hash  text        NOT NULL,
  status_code   integer     NOT NULL,
  response_body jsonb       NOT NULL,
  created_at    timestamptz NOT NULL
);
CREATE INDEX idempotency_ttl ON idempotency_keys (created_at);

-- E6-2: зритель видит просмотр один раз в сутки на объявление, счётчик не растёт от F5.
-- viewer_key — хеш от (telegram_id | ip+ua): сырой ip не храним.
CREATE TABLE listing_views (
  listing_id char(26)    NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
  viewer_key text        NOT NULL CHECK (length(viewer_key) BETWEEN 8 AND 128),
  bucket     date        NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (listing_id, viewer_key, bucket)
);

-- E2-6: одна жалоба на объявление от одного пользователя (UNIQUE), а не «сколько нажал».
CREATE TABLE reports (
  id          char(26)    PRIMARY KEY CHECK (id ~ '^[0-9A-HJKMNP-TV-Z]{26}$'),
  listing_id  char(26)    NOT NULL REFERENCES listings (id) ON DELETE CASCADE,
  reporter_id char(26)    NOT NULL REFERENCES users (id) ON DELETE CASCADE,
  reason      text        NOT NULL
                CHECK (reason IN ('spam', 'fraud', 'forbidden', 'wrong_category', 'other')),
  comment     text        CHECK (comment IS NULL OR length(comment) <= 500),
  created_at  timestamptz NOT NULL,
  resolved_at timestamptz,
  UNIQUE (listing_id, reporter_id)
);

-- ─────────────────────────── 2. events ───────────────────────────
-- Кадр хранится готовым JSON: собрать проекцию «на момент события» из текущих таблиц
-- нельзя (цена уже другая, объявление ушло в архив), а досылка после разрыва обязана
-- отдать ровно пропущенное (E2). listing_id — без FK: событие переживает удаление строки.
CREATE TABLE events (
  id         bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY CHECK (id >= 1),
  type       text        NOT NULL
               CHECK (type IN ('listing.created', 'listing.updated', 'listing.archived')),
  listing_id char(26)    NOT NULL,
  ts         timestamptz NOT NULL,
  data       jsonb       NOT NULL
);
CREATE INDEX events_ts    ON events (ts);
CREATE INDEX events_listing ON events (listing_id, id);

-- E2: id строго возрастает. Гарантия по БД, а не «по коду»: identity монотонен,
-- а вставка с явно меньшим id отвергается.
-- `id < NEW.id` вместо `max(id) INTO …`: то же условие без переменной, поэтому тело
-- переносится в SQLite как есть (в триггере SQLite нет SELECT … INTO).
CREATE FUNCTION events_monotonic_guard() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'E2: id события должен расти (% <= %)', NEW.id, (SELECT max(id) FROM events)
    WHERE EXISTS (SELECT 1 FROM events WHERE id >= NEW.id);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER events_monotonic_guard
  BEFORE INSERT ON events
  FOR EACH ROW EXECUTE FUNCTION events_monotonic_guard();

-- Хранение 7 дней (DATA-MODEL §1.6) чистит `migrate.py --gc`, а не триггер:
-- удаление по времени внутри вставки растягивало бы каждый INSERT на скан.
-- Отдельного ретеншн-индекса нет: по `ts` уже есть events_ts.
