# tg-board: как устроен проект

Карта сверена с кодом, а не с README/планом: каждая стрелка и путь ниже выведены
из конкретных файлов. Где код и документы расходятся — это отмечено, потому что
карта должна показывать то, что **есть**, а не то, что задумано (§5).

## 1. Карта папок и зависимостей

Четыре слоя: **запуск** (что набирают в консоли), **исполнение** (что эти команды
поднимают), **клиент** (браузер/Telegram) и **контракт и документы** (входы,
которые ничего не исполняют). Пунктир — «запускает/читает», сплошная —
`import`/HTTP.

```mermaid
flowchart TB
    subgraph launch["Запуск (tools/, server/)"]
        standup["tools/stand-up.sh"]
        devsrv["tools/dev-server.py"]
        seed["server/stub/seed.py"]
        tunnel["tools/tunnel-up.sh"]
        envlocal[".env.local"]
        serve["server/serve.py"]
        botentry["server/bot/handlers.py"]
        smoke["tools/smoke-app.mjs<br/>debug-app.mjs · shot.mjs"]
    end

    subgraph runtime["Исполнение (server/)"]
        coreapp["core/app.py<br/>HTTP + SSE + статика"]
        store["core/store.py<br/>проекции ListingCard / Listing / Pending"]
        dotenv["core/dotenv.py"]
        migrate["db/migrate.py"]
        dialect["db/dialect.py<br/>SQL → SQLite"]
        schema["db/001_schema.sql (PG) · 002_sqlite_search.sql"]
        tests["db/test_invariants.py<br/>test_*.py (офлайн)"]
        sqlite[("SQLite: /tmp/board.db")]
    end

    subgraph client["Клиент (браузер / Telegram)"]
        app["app/index.html · app.js · styles.css"]
        media["media/seed/ · media/media/<br/>фото стенда и загрузок"]
    end

    subgraph contract["Контракт и документы"]
        parts["server/openapi.part-*.yaml<br/>openapi.head.yaml"]
        openapi["server/openapi.yaml"]
        contracttools["build_openapi.py · check_examples.py<br/>lint_yaml_scalars.py · _assemble_parts.py"]
        docsmd["API-TRACE.md · DATA-MODEL.md"]
        docs["docs/ · admin/ · plans/"]
        evidence["evidence/b0…b10/"]
    end

    standup -.->|"сид + dev-server + Chromium"| seed
    standup -.-> devsrv
    standup -.->|"curl /api/v1/health"| coreapp
    devsrv -->|"app.serve(allow_anonymous_write=True)"| coreapp
    serve -->|"app.serve(...)"| coreapp
    serve -.->|"WEBAPP_URL, BOT_TOKEN"| envlocal
    tunnel -.->|"пишет WEBAPP_URL (ngrok)"| envlocal
    botentry -.->|"BOT_TOKEN (long polling)"| envlocal

    coreapp --> store
    coreapp --> dotenv
    botentry --> dotenv
    coreapp --> migrate
    migrate --> dialect
    migrate --> schema
    dialect -.->|"читает"| schema
    tests --> migrate
    tests -.-> dialect
    seed --> migrate
    coreapp -->|"sqlite3"| sqlite

    app -->|"GET/POST/PATCH/DELETE /api/v1/*"| coreapp
    app -->|"EventSource /api/v1/events"| coreapp
    coreapp -.->|"GET /, /seed/*, /media/*"| app
    coreapp -.->|"отдаёт файлы"| media

    parts -.-> openapi
    contracttools --> openapi
    coreapp -.->|"реализует подмножество"| openapi
    docs -.-> docsmd
    evidence -.->|"доказательства к плану"| docs
    smoke -.->|"CDP :9333"| app
```

**Слой «Контракт и документы»** (подграф `contract`) — это всё, что описывает
поведение системы, но само не исполняется в рантайме; на диаграмме его выдают
пунктирные стрелки. Ядро слоя — **контракт API**: `server/openapi.yaml`
(OpenAPI 3.1.0, 15 путей / 18 операций) — единственное машинночитаемое описание
эндпоинтов, схем запросов/ответов и кодов ошибок, по которому сверяются `app.js`
(какие пути вызывать) и `core/app.py` (что должно быть реализовано). Файл
**сгенерирован**: шапка `openapi.head.yaml` + `openapi.part-paths.yaml` +
`openapi.part-moderation.yaml` + `openapi.part-components.yaml` +
`openapi.part-schemas.yaml` собираются `build_openapi.py` в один файл с баннером
«СФАБРИКОВАНО» — поэтому править нужно части, а не `openapi.yaml`.
`check_examples.py` проверяет примеры из контракта по его же схемам,
`lint_yaml_scalars.py` — опасные `: ` в plain-scalar'ах, `_assemble_parts.py` —
одноразовый скрипт сборки частей из `b2` (лежит рядом, в сборке не участвует).
Остальное в слое — **документы**: `API-TRACE.md` (какая операция закрывает какой
пункт требований), `DATA-MODEL.md` (инварианты `U1–U3, L1–L5, P1–P3, C1, E2`),
`docs/`, `admin/`, `plans/`, `evidence/`.

| Папка / файл | Что это | На что опирается |
|---|---|---|
| `app/` | TMA-клиент: ванильные `index.html`, `app.js` (1486 строк), `styles.css`. Лента, карточка, форма, «Мои», очередь — всё в `app.js` | API `server/core` по `location.origin`; пути — из `openapi.yaml` |
| `server/serve.py` | боевой запуск: без анонимной записи, явные `--origins`, `public_base` из `WEBAPP_URL` | `core.app.serve`, `core.dotenv`, `db/migrate` |
| `server/core/` | `app.py` — HTTP-роутинг (`http.server`), SSE, CORS, статика, `/media`; `store.py` — проекции `ListingCard`/`Listing`/`Pending`; `dotenv.py` — `.env.local` для сервера **и** бота | `db/migrate.connect` (регистрирует `regexp`); инварианты держит схема, а не обработчик |
| `server/db/` | `001_schema.sql` (диалект PostgreSQL), `dialect.py` (транслятор в SQLite), `migrate.py`, `002_sqlite_search.sql` (LIKE вместо `tsvector`), `test_invariants.py` | `001_schema.sql` — единственный источник схемы |
| `server/bot/` | `handlers.py`: `/start`, `/start listing_<id>`, `/new`, `/help`, кнопка меню; `test_bot.py` | `core.dotenv` + HTTP API (БД не читает) |
| `server/stub/seed.py` | генератор данных стенда | `db/migrate` |
| `server/openapi*.yaml`, `build_openapi.py`, `check_examples.py`, `lint_yaml_scalars.py`, `_assemble_parts.py` | контракт: 15 путей, **18 операций** (по `API-TRACE.md`), проверки примеров | `openapi.part-*.yaml` |
| `server/API-TRACE.md`, `DATA-MODEL.md` | трассировка операций и модель данных с инвариантами `U*`/`L*`/`P*` | `openapi.yaml`, `001_schema.sql` |
| `tools/` | `stand-up.sh` (стенд), `tunnel-up.sh` (ngrok → `.env.local`), `smoke-app.mjs`/`debug-app.mjs`/`shot.mjs`/`enter-phone.mjs` (CDP :9333), `capture-b1a.sh`/`parse-b1a.py` (съёмка эталона через `reakit`) | `server/`, `app/`, Chromium |
| `docs/`, `admin/`, `plans/` | `SITE_REQUIREMENTS.md`, `UX-SPEC.md`; `ADMIN.md` (запуск в Telegram); план блоков `b0…b10` | — |
| `evidence/` | доказательства по блокам плана (см. §4) | `plans/tg-board-implementation.md` |
| `media/` | `seed/` — фото-заглушки (генерирует `stand-up.sh`), `media/` — загрузки `POST /api/v1/media`; отдаются сервером по `/seed/*` и `/media/*` | `core/app.py::_static` |
| `build/` | пустой каталог, в git не отслеживается | — |

## 2. Поток данных: подача объявления

Пути и заголовки — из `app/app.js` и `server/core/app.py`. Фото грузятся **во время
заполнения формы** (шаг 1), а создание объявления получает готовый список `photoIds`.

```mermaid
sequenceDiagram
    participant U as Пользователь
    participant A as app/app.js
    participant C as server/core/app.py
    participant D as SQLite (схема 001)

    U->>A: шаг 1: заголовок, категория, город, фото
    A->>C: POST /api/v1/media (тело — JPEG, Authorization: Bearer initData)
    C->>D: INSERT listing_photos (listing_id = NULL)
    C-->>A: 200 { mediaId, url, width, height }
    U->>A: шаг 2–3: цена, описание, контакты
    A->>C: POST /api/v1/listings (Idempotency-Key, photoIds[])
    C->>D: INSERT listings (status = 'pending')
    C->>D: UPDATE listing_photos SET listing_id, position
    C->>D: INSERT idempotency_keys
    alt БД отвергла правило (L1, L3, L4, l_phone_by_method)
        C-->>A: 422 validation_failed / 409 active_limit
    else ключ идемпотентности повторён с другим телом
        C-->>A: 409 idempotency_conflict
    else ок
        C-->>A: 201 Created (pending) + eventId
    end
    A-->>U: экран «успех»: «проверим и опубликуем»
```

Что здесь важно и неочевидно из кода:

- `create_listing` вставляет объявление **без** `phone_enc` (комментарий «здесь
  `phone` не принимается»), поэтому `contactMethod: "phone"` упирается в
  `l_phone_by_method` и даёт `422` — телефон появится только с `b5`;
- «медиа загружено — объявления ещё нет» в успешном сценарии не бывает: UI не
  отправляет форму, пока есть незавершённая загрузка (`uploading`);
- инварианты проверяет **схема** (`001_schema.sql` + триггеры), обработчик только
  переводит `IntegrityError` в `422`/`409` — отдельного «шага проверки» в рантайме нет.

### Статусы объявления (то, что реально делает `app.py`)

```mermaid
flowchart LR
    pending["pending<br/>создано, в ленте нет"]
    active["active<br/>в публичной ленте"]
    rejected["rejected<br/>+ rejectionReason"]
    archived["archived<br/>снято, без контактов"]

    pending -->|"POST /moderation/listings/{id}<br/>action=approve → listing.created"| active
    pending -->|"action=reject + reason<br/>(без reason — 422)"| rejected
    active -->|"DELETE /listings/{id}<br/>→ listing.archived"| archived
    active -->|"PATCH (любое поле, кроме contactMethod)<br/>→ listing.archived"| pending
    rejected -->|"PATCH (кроме contactMethod)<br/>сбрасывает rejectionReason"| pending
    rejected -->|"DELETE /listings/{id}"| archived
    archived -->|"POST /listings/{id}/restore<br/>→ снова pending"| pending
```

Отсюда — особенности, которые карта фиксирует как факт (а не как замысел):

- `PATCH`, меняющий что-то кроме `contactMethod`, **снимает** объявление из ленты:
  `active` уходит в `pending`, и клиенту это отдаётся событием `listing.archived`
  (комментарий в `update_listing`); правка только способа связи статус не меняет;
- `DELETE` для `pending` — `409 status_conflict` (так предписано `L5`), для
  `active` и `rejected` — разрешён;
- `GET /my/listings` отдаёт свой список любого статуса с `rejectionReason` и
  счётчиками; `GET /listings` — только `active` (или всё изменённое при `?since=`);
- вход в `archived` из `rejected` — это «снять отклонённое», поэтому объявление
  можно убрать из «Моих», не дожидаясь проверки.

## 3. Realtime (SSE): как есть и где шов

Сервер (`app.py::_sse`) отдаёт **именованные** события: `id:`, `event: listing.created|
listing.updated|listing.archived`, `data:` с JSON; при тишине — `: ping` (heartbeat
`SSE_HEARTBEAT_SECONDS = 15`), заголовок `X-Accel-Buffering: no`; догон по
`Last-Event-ID` (заголовок) или `?lastEventId=` (так ходит клиент).

```mermaid
sequenceDiagram
    participant A as app/app.js
    participant C as server/core/app.py
    participant D as SQLite: events

    A->>C: new EventSource('/api/v1/events?lastEventId=N')
    C-->>A: 200 text/event-stream + ": connected"
    Note over C: emit(): INSERT INTO events, notify_all()
    C-->>A: id: 7 · event: listing.created · data: {...}
    C-->>A: id: 8 · event: listing.updated · data: {...}
    C-->>A: ": ping" каждые 15 с
    Note over A: onmessage → фильтр type === 'listing.created'<br/>→ пилюля «↑ N новых объявлений»<br/>(лента не перерисовывается сама)
```

Шов, который видно по коду: клиент подписан на `eventSource.onmessage`, а сервер
шлёт события с полем `event:`. Браузер отдаёт такие кадры в
`eventSource.addEventListener(type, …)`, и `onmessage` для них не вызывается —
отдельного `addEventListener` в `app.js` нет. Второй фильтр —
`type === 'listing.created'`; `listing.updated`/`listing.archived` клиент не
обрабатывает. Без SSE лента работает через ручное обновление (`onerror`). Это
**факт по коду**, а не предложение правки: исправление потребует отдельной задачи
и прогона `tools/smoke-app.mjs`.

## 4. `evidence/` — доказательства по блокам плана

Раздел «Состояния диагностики (evidence/b0)» из прежней версии карты **не про
tg-board**: это вывод внешнего инструмента `reakit`/`rea doctor` (REA 6.7.0),
сохранённый для гейта `b0` плана. В `diag.json` `doctor.healthy: false`, и
`ok: false` у **десяти** проверок (`hopper`, `ghidra`, `ida-registration`, `jadx`,
`kuna-installation`, `skill:identity`, `registration:claude_code|copilot_cli|vscode`),
а не у трёх, как рисовала прежняя схема. Сам гейт при этом пройден:
`selftest.json` — 11/11 `pass`, `mcp.doctor: healthy`.

| Папка | Какие файлы есть сейчас |
|---|---|
| `b0/` | `diag.json`, `selftest.json`, `where.json` — вывод `reakit` (окружение, не проект) |
| `b1a/` | `login-full.png`, `login-qr.png` — вход в Telegram Web для съёмки эталона |
| `b3/` | `README.md`, `applied-schema.txt`, `environment.txt`, `sqlite-ddl.sql`, `unittest.log`, `mutation.log`, `mutation_check.py` |
| `form-next-button/` | `README.md` (разбор бага) |
| `b1b/ b1c/ b2/ b4/ b5/ b6/ b6a/ b7/ b8/ b9/ b10/` | пусто: каталоги созданы, артефактов нет |

## 5. Расхождения «документы vs код» (здесь не исправлены)

| Где | Что написано | Что в коде |
|---|---|---|
| `README.md`, таблица API | 11 строк API | в `openapi.yaml` 15 путей / 18 операций (`API-TRACE.md`): `app.py` реализует ещё `/listings/{id}/views`, `/stats/listings/{id}`, `/moderation/queue`, `/moderation/reports`, `/listings/{id}/contact\|restore` и `DELETE /listings/{id}` |
| `README.md`, «Тесты» | «39 — инварианты схемы», «13 — бот» | `evidence/b3/README.md` и `unittest.log` фиксируют **37** |
| `server/core/__init__.py` (docstring) | «media/moderation/stats/contact — это `b5`, их здесь нет, 404» | все перечисленные пути в `app.py` реализованы; `404 not_implemented` остаётся только для неизвестных `/api/*` |
| `server/core/app.py` (docstring сверху) | «модуль заменяется, когда появится `b5` целиком (модерация, медиа, …)» | модерация и медиа уже есть — граница сдвинулась |
| `GET /api/v1/health` | README: «в том числе `anonymousWrite`» | поле есть, но при `serve.py` всегда `false`; `true` — только у `dev-server.py` |
| `.env.local` пишут двое | в `.env.example` — «его пишет `tools/tunnel-up.sh`» | `write_env()` не восстанавливает удалённые ключи и штампует `WEBAPP_URL=<url>/` (с `/` в конце) в конец файла. Если файл нарезан из шаблона один раз, порядок и ключи сохраняются; если `WEBAPP_URL` из файла пропал (так сейчас) — `BOT_TOKEN`, `BOT_USERNAME`, `MODERATORS` уже ничем не вернуть, и бот отвечает «не задан BOT_TOKEN», хотя ключ в файле есть (пустой) |

Исправлено после сверки с кодом:

- `check` раньше гонял страницу пайпом `curl … "$url/" \| grep -q
  'telegram-web-app.js'` — `grep -q` выходит на первом совпадении, curl получает
  SIGPIPE и печатает `curl: (23) Failure writing output to destination` (с
  `pipefail` — код 141). Теперь страница скачивается в `mktemp`-файл и
  проверяется из файла; `sh` (dash) и `bash` дают `exit=0`;
- подсказка `start` печатала несуществующее действие `sh tools/tunnel-up.sh bot`
  (валидные: `start`, `url`, `check`, `stop`) — теперь
  `python3 -m bot.handlers` из каталога `server/`;
- README повторял `cd server &&` в двух строках подряд: вторая исполнялась бы из
  `server/` и отвечала `cd: server: No such file or directory` — исправлено.

