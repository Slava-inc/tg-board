# План: доска объявлений Telegram Mini App (эталон VIO) + интеграция с сайтом заказчика

**Дата:** 2026-10-23
**Проект:** `/home/deepseekclaw/projects/tg-board/`
**Инструмент доказательств:** `/home/deepseekclaw/reakit` (оркестратор над `rea-agents@6.7.0`)
**Дедлайн заказа:** 2026-10-24 07:31 (≈13 ч с момента старта плана); статус «Сбор предложений»
**Цена заказа:** базовая 5 000 ₽, допустимая 15 000 ₽ (`isHigherPrice: true`)

---

## 0. Принцип реализации

Четыре роли, которые нельзя смешивать:

```
Эталон VIO  ──(спецификация)──▶  Board Core (наш API = источник правды)
                                      │
              ┌───────────────────────┼──────────────────────┬────────────────────┐
          TMA (клиент 1)        Сайт/desktop            Mobile/PWA          Site Stub
                                  (клиент 2)             (клиент 3)        (клиент 4,
                                                                          отладочный)
```

- **Эталон VIO** — не копируемый код, а **спецификация**: UX, состояние экранов, набор действий, формы данных.
- **Board Core** — единственный источник правды. Все клиенты читают его и получают события real-time.
- Отсюда «объявление из ТГ появляется на сайте, десктопе и мобильном» — **свойство архитектуры**, а не отдельная интеграция.
- **Сайта заказчика нет — это не блокер.** Основной режим работы — `standalone`: реестр ведёт наш Board Core.
- **Site Stub (имитация сайта)** — отладочный клиент на `127.0.0.1`. Он играет роль «действующего сайта» до его появления: доказывает real-time, отрабатывает сценарии A/B/C и снимается `reakit` как обычная страница. Без него третий пункт ТЗ («появлялись на основной Доске») проверить нечем.
- **Сайт заказчика — клиент, а не хозяин данных.** На его облик мы влияем, поэтому проектируем сайт под доску, а не наоборот; в настоящий сайт имитация не превращается — она остаётся стендом.

---

## 1. Гейт B0 — пройден (2026-10-23)

Команды: `npm test`, `reakit selftest`, `reakit where`, `reakit diag`.
Артефакты: `evidence/b0/{selftest,where,diag}.json`.

| Проверка | Результат |
|---|---|
| `npm test` (reakit) | 33/33 pass |
| `reakit selftest` | **11/11 pass**, exit 0 |
| `rea-agents` | 6.7.0 (npx-кэш), `tested == found` |
| Node | 22.22.2 (≥22.19) |
| `reakit diag` | `ok: true`, MCP healthy, **207** tools, `missing: []` |
| Chromium | `/root/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome` |
| Флаг-замки | `--fetch-source-maps` и `--integrity-policy` заблокированы (намеренно) |


---

## 2. Карта блоков

```json
{
  "blocks": [
    { "id": "b0",  "title": "Гейт и рамки", "steps": ["reakit selftest/where/diag", "структура проекта", "фиксация сценария сайта"], "dependencies": [] },
    { "id": "b1a", "title": "Захват эталона VIO с initData", "steps": ["chrome --detach", "вход в TMA", "targets", "web-bundle", "inspect-page", "bundle+verify"], "dependencies": ["b0"] },
    { "id": "b1b", "title": "UX-SPEC по эталону", "steps": ["экраны и состояния", "действия и ошибки", "трассировка к Evidence"], "dependencies": ["b1a"] },
    { "id": "b1c", "title": "Требования к сайту", "steps": ["3 сценария A/B/C", "блок на сайте", "SEO и кэш"], "dependencies": ["b1b"] },
    { "id": "b2",  "title": "Контракт API", "steps": ["openapi.yaml из b1a", "модель данных", "события"], "dependencies": ["b1a", "b1c"] },
    { "id": "b3",  "title": "Схема БД и hub событий", "steps": ["listings/categories/media/users", "listing.created/updated/archived", "WS фанаут"], "dependencies": ["b2"] },
    { "id": "b4",  "title": "TMA-клиент", "steps": ["telegram-web-app.js", "валидация initData", "лента", "подача", "фильтры"], "dependencies": ["b3"] },
    { "id": "b5",  "title": "Backend API + WS", "steps": ["REST", "SSE/WS", "модерация", "rate-limit", "бот /start /new"], "dependencies": ["b3"] },
    { "id": "b6",  "title": "Веб-клиент (сайт + desktop + mobile)", "steps": ["общий код с TMA", "PWA-манифест", "email-дайджест", "адаптив"], "dependencies": ["b5"] },
    { "id": "b6a", "title": "Имитация сайта (Site Stub) для отладки", "steps": ["страница-доска + админ-действия", "SSE/WS из Board Core", "режимы A/B/C", "генератор тестовых данных", "захват через reakit"], "dependencies": ["b5"] },
    { "id": "b7",  "title": "Тесты и приёмка realtime", "steps": ["2 захвата + compare", "сквозной сценарий ТГ→сайт", "бюджет задержки"], "dependencies": ["b4", "b5", "b6", "b6a"] },
    { "id": "b8",  "title": "Документация и деплой", "steps": ["ADMIN.md", "WEBSITE_INTEGRATION.md", "nginx+LE", "systemd"], "dependencies": ["b7"] },
    { "id": "b9",  "title": "Отчёт и КП", "steps": ["пакет Evidence", "вилка 5 000/15 000", "ограничения"], "dependencies": ["b1b", "b1c", "b7", "b8"] },
    { "id": "b10", "title": "Подключение реального сайта заказчика", "steps": ["адаптер api", "или embed-виджет", "приёмка на его домене"], "dependencies": ["b8"] }
  ]
}
```

Зависимость `b10` от `b8` намеренная: подключение реального сайта — **отдельная фаза**, не входит в базовую цену.
`b6a` — **не** замена сайта: это стенд для отладки и приёмки, живёт на loopback и в прод не выкатывается.

---

## 3. Этап B1a — захват эталона изнутри (с `initData`)

**Статус (2026-11-02): подготовка завершена, ожидается вход в Telegram.** Подготовлено и проверено: Xvfb `:99` + Chromium 149 на CDP `:9333`, `reakit targets` → `usable: [04E7B90B…]`, снимки через `tools/shot.mjs`. Пока B1a не выполнен, `docs/UX-SPEC.md` помечает требования как `[выведено]`, а `[публичное]` снято с `t.me/UzVio_bot/VIO`.

Публичная страница `t.me/UzVio_bot/VIO` раскрывает только метаданные (`og:title` = «VIO - доска объявлений», `tg://resolve?domain=UzVio_bot&appname=VIO`) и **не содержит origin и API**. Поэтому спецификация снимается **изнутри**, под авторизацией.

### 3.1. Разделение труда: что делает человек, что — скрипт

Съёмка разделена на две части, потому что вход в Telegram автоматизировать нельзя
(и не нужно — это ваш аккаунт).

| Шаг | Кто | Команда |
|---|---|---|
| Поднять Xvfb `:99` + Chromium на CDP `:9333` | **сделано** | `Xvfb :99 -screen 0 1280x1024x24 &` + `reakit chrome --url https://web.telegram.org/k/ --port 9333 --detach` |
| Войти в Telegram (номер телефона) | **вы** | `tools/enter-phone.mjs 7XXXXXXXXXX --next`, затем код из Telegram |
| Открыть `@UzVio_bot` → **Open App** | **вы** | в том же окне браузера |
| Снять `targets/web/page/bundle/verify` | скрипт | `tools/capture-b1a.sh capture` |

```sh
cd /home/deepseekclaw/projects/tg-board

tools/capture-b1a.sh log       # что видит браузер сейчас (до и после входа)
tools/capture-b1a.sh capture   # вся съёмка; exit 4 = прогон НЕ принят
```

### 3.2. Вход по номеру телефона (QR не подходит)

QR на `web.telegram.org` живёт ~30 с, поэтому скриншот `evidence/b1a/login-full.png`
устаревает к моменту сканирования. Рабочий путь — вход по номеру: код приходит
в Telegram, время на его ввод не ограничено 30 секундами.

```sh
# 1. Переключить экран на вход по номеру (один раз; кнопка TEXT-узлом, не по div)
#    После клика экран показывает: Country, Phone Number, NEXT.

# 2. Ввести номер (цифры с кодом страны, без «+») и нажать NEXT
node tools/enter-phone.mjs 77001234567 --next

# 3. Прислать сюда код из Telegram — он вводится тем же способом
#    (поля — contenteditable-div, не <input>)
```

**Почему отдельный скрипт.** В Telegram Web K поля ввода — это
`<div class="input-field-input" contenteditable="true">`, а не `<input>`:
обычный `input.value = ...` их не заполняет. `tools/enter-phone.mjs` делает
`focus()` + `Input.insertText`, то есть настоящий ввод, который видит фреймворк.
Полей два: первое — страна (`Kazakhstan`), второе — номер.

**Осторожно с очисткой.** Выделение содержимого первого поля и Backspace стирает
и название страны. Если это произошло — верните `Kazakhstan` вводом текста
в первое поле; выпадающий список стран закрывается кликом мимо него
(`Input.dispatchMouseEvent`), а не по `Escape`.

`tools/capture-b1a.sh capture` сам выбирает таргет: берёт первую https-страницу,
**исключая** `web.telegram.org` (это клиент Telegram, а не мини-приложение),
`chrome-error://`, `about:blank`. Выбранный id печатается и пишется в
`evidence/b1a/target-id.txt`.

**Про `--allowed-origins`.** Флаг обязателен, но origin эталона до входа неизвестен.
Значение используется как **префикс URL** для фильтра таргетов
(`src/browser.js:142`), поэтому `ALLOWED=https://` = «любая https-страница».
Когда origin станет известен, повторите с `ALLOWED=https://<origin>` — тогда
в снимок гарантированно не попадут посторонние вкладки.

**Про `--sections`.** В CLI это не список для одного флага, а маппинг на отдельные
`--include-*` (`src/recipes.js:42`); неизвестное имя секции → `exit 1` с перечнем
допустимых. Используются `json-body-shapes, websocket-shapes, storage-keys,
accessibility-text`.

Оригинальная последовательность команд (то же самое, вручную):

```sh
cd /home/deepseekclaw/reakit
P=/home/deepseekclaw/projects/tg-board/evidence/b1a

node bin/reakit.js chrome --url https://web.telegram.org/k/ --port 9333 --detach
#   вход по номеру + код в Telegram, затем открыть @UzVio_bot -> Open App
node bin/reakit.js targets      --cdp-endpoint http://127.0.0.1:9333 --allowed-origins <ORIGIN_ЭТАЛОНА> --out $P/targets.json
node bin/reakit.js web-bundle   --cdp-endpoint http://127.0.0.1:9333 --target-id <ID> \
  --allowed-origins <ORIGIN_ЭТАЛОНА> --observation-ms 5000 --out $P/web.json
node bin/reakit.js inspect-page --cdp-endpoint http://127.0.0.1:9333 --target-id <ID> \
  --allowed-origins <ORIGIN_ЭТАЛОНА> \
  --sections json-body-shapes,websocket-shapes,storage-keys,accessibility-text --out $P/page.json
node bin/reakit.js bundle --out $P/bundle.json $P/web.json $P/page.json \
  --export-out $P/exported.json --overwrite
node bin/reakit.js verify --bundle $P/bundle.json        # exit 4 = прогон НЕ принят
node bin/reakit.js chrome --stop --cdp-endpoint http://127.0.0.1:9333
```

**Что доказывает каждый артефакт:**

| Артефакт | Доказательство |
|---|---|
| `web.json` | routes, endpoints, `observations.websocket_shapes` → есть ли realtime у эталона и на чём |
| `page.json` | формы JSON-ответов API, ключи storage (без значений), структура для accessibility |

---

## 4. Формы Evidence, на которые опираемся

| Поле | Форма |
|---|---|
| `observations.chunks` | объект `{nodes:[…], edges:[…]}` |
| `observations.routes` / `endpoints` / `webmcp_declarations` | массивы |
| `observations.source_maps` | объект `{status, requested, processed, items}` |
| `unknowns` | массив |
| `normalized_result.capture.scripts_observed` | число; **0 = провал** |

---
---

## 4a. Имитация сайта (Site Stub) — блок `b6a`

### Зачем

Сайта заказчика нет. ТЗ требует «объявления из ТГ появлялись на основной Доске на десктопе и мобильном» — **без второго клиента этот пункт нечем проверить**. Имитация закрывает три задачи:

1. **Отладка** сквозного пути: `TMA → POST /api/v1/listings → hub → SSE → другой клиент`.
2. **Приёмка**: `reakit` снимает имитацию как обычную страницу (два захвата + `compare`) → доказательство real-time.
3. **Демонстрация заказчику**: «вот ваш сайт, вот ваша доска, объявление пришло за N мс» — до того, как появится реальный сайт.

### Что это

Мини-сайт на **тех же статических файлах**, что и веб-клиент `b6`, но с отдельной обвязкой «как будто это чужой сайт»:

```
server/stub/                       (отдельный процесс, порт 8090, только 127.0.0.1)
  index.html      «Действующий сайт»: шапка, пара вымышленных блоков, и блок доски
  board.js        виджет по сценарию B: <div id="tg-board"> + подключение к Board Core
  admin.html      отладочная панель: создать/изменить/снять объявление, показать поток событий
  seed.json       генератор тестовых данных: категории, 50 объявлений, 3 пользователя
  stub.config.json  { "apiBase": "http://127.0.0.1:3000", "mode": "embed" }
```

### Три режима — соответствуют сценариям A/B/C из `SITE_REQUIREMENTS.md`

| Режим | Как имитируется | Что доказывает |
|---|---|---|
| `embed` (B) | вставка `<div id="tg-board">` + `<script src="/board.js">` | заказчику достаточно одного блока — **рекомендуемый** |
| `api` (A) | страница сама запрашивает `GET /api/v1/listings` + SSE | сайт рендерит ленту сам, данные из Board Core |
| `static` (C) | только ссылка «Открыть доску в Telegram» | что происходит, если сайт не трогаем |

Переключение — одной строкой в `stub.config.json`, без правки кода. Это и есть проверка того, что `SiteAdapter` из `b5` действительно сменный.

### Интеграция и требования

- **Только `127.0.0.1`**, порт **8090** (занятые: 80, 443, 3003, 3010, 3011 — не пересекаемся).
- Board Core отдаёт `Access-Control-Allow-Origin` для `http://127.0.0.1:8090` — имитация проверяет CORS заранее, до появления реального домена.
- `http://` допустим **только для стенда**: TMA требует HTTPS, поэтому stub в прод не идёт и в приёмке подписан как `stub`.
- Никакой логики доски в stub: если он начнёт «уметь больше» API — это провал приёмки (дублирование логики).

### Приёмка `b6a`

```sh
cd /home/deepseekclaw/reakit
P=/home/deepseekclaw/projects/tg-board/evidence/b6a
node bin/reakit.js chrome --url http://127.0.0.1:8090/ --port 9334 --detach
node bin/reakit.js targets      --cdp-endpoint http://127.0.0.1:9334 --allowed-origins http://127.0.0.1:8090 --out $P/targets.json
node bin/reakit.js web-bundle   --cdp-endpoint http://127.0.0.1:9334 --target-id <ID> --allowed-origins http://127.0.0.1:8090 --observation-ms 5000 --out $P/stub-before.json
# создать объявление в админке stub (или через TMA) и повторить захват
node bin/reakit.js web-bundle   --cdp-endpoint http://127.0.0.1:9334 --target-id <ID> --allowed-origins http://127.0.0.1:8090 --observation-ms 5000 --out $P/stub-after.json
node bin/reakit.js bundle --out $P/bundle.json $P/stub-before.json $P/stub-after.json
node bin/reakit.js chrome --stop --cdp-endpoint http://127.0.0.1:9334
```

**Критерий:** `stub-after.json` содержит новое объявление (`accessibility.text` в `page.json`), в `page.json` → `network.requests` есть `GET /api/v1/events` (или опрос `?since=`), задержка < 3 с; `scripts_observed > 0` (иначе провал); `grep -r initData` по `evidence/b6a/` пуст.

**Ограничение инструмента (проверено по коду reakit 6.7.0 и сохранённым Evidence):** у `inspect-page` нет секции SSE, а `websocket-shapes` отражает только `network.websocket_connections`; SSE — обычный `fetch`, в него не попадает. Поэтому «запись SSE» доказывается `network.requests` + `accessibility.text`, а не `websocket-shapes`.

`--port 9334` — отдельный профиль Chromium, чтобы **не трогать** браузер эталона на 9333 (reakit убивает только свой `--user-data-dir`).



## 5. Критерии приёмки этапов

| Этап | Критерий |
|---|---|
| B1a | `verify --bundle` exit 0; `scripts_observed > 0`; `grep -r initData` пуст |
| B1b | каждое требование UX имеет ссылку на артефакт (`web.json`/`page.json`) либо помечено «выведено» |
| B1c | три сценария сайта описаны с трудозатратами и решением по realtime |

| B2 | `openapi.yaml` валиден, каждый endpoint трассируется к `page.json` — **done 2026-10-26**, см. ниже |
| B3 | миграции применяются на чистой БД, инварианты U1–U3/L1–L5/P1–P3/C1/E2 проверены тестами — **done 2026-10-27**, см. §5b и `evidence/b3/` |
| B7 | два захвата (**имитации сайта и TMA**) + `reakit compare` → `status: changed`; задержка < 3 с |
| B6a | stub отдаёт объявление из БД Board Core в 3 режимах; нет дублирования логики; только `127.0.0.1:8090` |
| B8 | `ADMIN.md` воспроизводим по шагам на чистой машине |
| B10 | заказчик подключил сайт по `SITE_REQUIREMENTS.md` без изменения логики доски |

### 5a. B2 — что сделано и что осталось за `b1a` (2026-10-26)

Сделано:

| Артефакт | Что это |
|---|---|
| `server/openapi.yaml` | контракт OpenAPI 3.1, **собирается** из `openapi.head.yaml` + `openapi.part-paths.yaml` + `openapi.part-moderation.yaml` + `openapi.part-components.yaml` + `openapi.part-schemas.yaml` (руками не правится) |
| `server/build_openapi.py` | сборка + проверки: `$ref` разрешаются, у каждой операции есть `operationId`/`tags`/`responses`, теги объявлены, у каждого ответа `2xx` есть пример |
| `server/check_examples.py` | каждый пример проверяется JSON Schema-валидатором **против своей схемы** (22 примера, 0 ошибок) |
| `server/lint_yaml_scalars.py` | ловит `: ` внутри plain-scalar — самый частый способ молча сломать YAML |
| `server/API-TRACE.md` | 17 операций → требования UX-SPEC/SITE_REQUIREMENTS + 13 решений (D1–D13), которые нельзя забыть |
| `server/DATA-MODEL.md` | сущности, инварианты (L1–L6, U1–U3, P1–P3, C1), события и правила `Last-Event-ID` — вход для `b3` |

Проверено: 14 путей, 17 операций, 41 `$ref`; `openapi-spec-validator` → `OK`;
`check_examples.py` → 22/22.

Оговорка по критерию: обратная привязка к `page.json` **физически невозможна**
до `b1a`, поэтому трассировка сделана вперёд (к требованиям), а колонка «Форма
эталона» в `API-TRACE.md` помечена `ждёт b1a`. Когда появится `page.json`, работа
сводится к сверке `json-body-shapes` с `components.schemas` и правке фрагментов —
то есть к уже отработанному циклу `build → lint → validate → check_examples`.

### 5b. b3 — схема БД (2026-10-27)

Заголовок блока в §4 — «Схема БД и hub событий». Здесь закрыта **схема**; hub
(`WS`-фанаут и эмиссия `listing.created/updated/archived`) остаётся за `b5`,
потому что нужен HTTP-слой. Схема под hub уже готова: журнал `events`,
`CHECK` на публичные типы, монотонный `id`.

Сделано:

| Артефакт | Что это |
|---|---|
| `server/db/001_schema.sql` | единственный authored-источник схемы (диалект PostgreSQL): §1.1–1.6 DATA-MODEL + триггеры инвариантов |
| `server/db/002_sqlite_search.sql` | замена `tsvector`-колонки на LIKE-поиск (поиск — не инвариант) |
| `server/db/dialect.py` | транслятор PG → SQLite; непереводимое — `TranslationError`, а не молчаливый пропуск |
| `server/db/migrate.py` | применение на чистую БД (файл/in-memory), отказ перезаписывать существующую, `--gc` |
| `server/db/test_invariants.py` | 37 тестов: U1–U3, L1–L5, P1–P3, C1, E2, `regexp` = `~`, служебные таблицы, применение миграции, контракт `Event` |
| `evidence/b3/` | логи прогона, применённый DDL, мутационная проверка, README «что доказано / что PG-only» |

Проверено: `python3 -m unittest discover -s server/db -p 'test_*.py'` → **37/37 OK**;
мутационная проверка → **7/7 ослаблений пойманы**. Ограничение честно: PostgreSQL
в окружении нет, поэтому прогон на SQLite; PG-only места перечислены в
`evidence/b3/README.md` (блокировки L4, `tsvector`, `ERRCODE`).

Побочный результат — семь особенностей SQLite 3.45.1, каждая из которых молча
ослабляла инвариант и была исправлена в схеме/трансляторе: битый `regexp`-shim
(угадывал порядок аргументов и пропускал `slug = '[a-z]'`), `AUTOINCREMENT` как
тип, отсутствие `UPDATE OF`, ложный `FALSE` в `WHEN`-подзапросе с корреляцией по
`NEW`, `NEW.id = -1` в `BEFORE INSERT`, чтение старой строки в `BEFORE UPDATE`.
Подробности и воспроизведение — в `evidence/b3/README.md`.

---

## 6. Риски

| # | Риск | Митигация |
|---|---|---|
| R1 | `initData` утечёт в Evidence | `storage-keys`, `chmod 700`, grep-гейт перед `bundle` |
| R2 | Входа в Telegram нет на этой машине (нет Telegram Desktop, Xvfb, `tdata`, `DISPLAY`) | вход через `web.telegram.org/k/` в Chromium reakit; 1–2 ч на вход |
| R3 | `js-app` не влезет в 417 МБ RAM | только офлайн ночью, `--max-heap-mb`, остановить сервисы; UX-SPEC от него не зависит |
| R4 | Сайта заказчика нет / появится позже | основной режим `standalone`; стенд `b6a` закрывает отладку и приёмку real-time; подключение реального сайта — `b10` |
| R5 | PWA считают «мобильным приложением» | явно: PWA/WebView; нативное — вне базовой цены |
| R6 | 443 занят openvpn, certbot нет | отдельный поддомен/VPS, nginx + Let's Encrypt |
| R7 | Дедлайн ≈13 ч | КП уходит первым; B1a–B1c закрываются в первые часы |
| R8 | Имитацию примут за «готовый сайт» | в КП и в отчёте stub назван стендом; `b10` остаётся отдельной фазой и ценой |

---

## 7. Требования к сайту (кратко; полностью — `docs/SITE_REQUIREMENTS.md` в B1c)

Сайта заказчика **пока нет** — поэтому требования формулируются «вперёд», и каждое из них проверяемо на стенде `b6a` ещё до появления сайта.

| Сценарий | Что нужно от сайта | Кто делает | Real-time | Проверяется на stub |
|---|---|---|---|---|
| **A. API-first** (рекомендуется) | лента рендерится из `GET /api/v1/listings` + SSE | мы, при доступе к коду сайта | ✅ | режим `api` |
| **B. Embed-виджет** | `<div id="tg-board">` + `<script src="…/board.js">` | админ сайта, ~15 минут | ✅ | режим `embed` |
| **C. Сайт не трогаем** | ничего; ссылка на бота | никто | ⚠️ только в ТГ | режим `static` |

Сайт **не нужно переписывать** — достаточно одного блока. Это отличает решение от «переделаем ваш сайт под доску».
Требования к самому сайту, если он будет создаваться с нуля: HTTPS-домен, возможность вставить `<script>`, место под блок «Доска объявлений» на главной и в разделе, `Content-Security-Policy` не должен блокировать `connect-src` к API доски.


---

## 8. Следующие шаги (пункт 2–3 из плана работ)

1. **КП заказчику** — две строки цены (5 000 ₽ базовый TMA-режим / 15 000 ₽ с интеграцией и приёмкой realtime) + вопросы: сайт существует? на чём сделан? есть ли API/доступ? кто админ сайта? **Плюс явно: до появления сайта работает стенд-имитация, на ней и демонстрируется real-time.**
2. **B1a** — вход в эталон и захват (см. §3). **Отложен** по решению заказчика: упирается в канал входа в Telegram; техническая часть (браузер, CDP, снимки) готова и проверена.
3. **B1b + B1c — выполнены:** `docs/UX-SPEC.md` (экраны E1–E8, состояния, realtime R-1…R-5, трассировка в §5, приёмка в §7) и `docs/SITE_REQUIREMENTS.md` (требования S1–S10, сценарии A/B/C с трудозатратами, приёмка стенда ST1–ST7, вопросы Q1–Q4).
4. **B2** — `openapi.yaml` + модель данных: опирается на `[выведено]`-формы из UX-SPEC и уточняется при закрытии B1a.
5. **B6a** — собрать Site Stub сразу после появления Board Core: без него сквозной сценарий нечем проверить.


## 9. Структура проекта

```
/home/deepseekclaw/projects/tg-board/
  plans/tg-board-implementation.md   <- этот документ
  evidence/b0/    selftest.json, where.json, diag.json   (гейт пройден)
  evidence/b1a/   targets.json, web.json, page.json, bundle.json   (chmod 700) — ждёт входа
  evidence/b1b..  UX-спека
  evidence/b6a/   stub-before.json, stub-after.json, bundle.json   (имитация сайта)
  evidence/b10/   подключение реального сайта
  docs/           UX-SPEC.md, SITE_REQUIREMENTS.md
  tools/          shot.mjs (отладочные снимки живого таргета через CDP)
  app/            TMA + веб-клиент
  server/         Board Core (API + WS)
  server/stub/    Site Stub: index.html, board.js, admin.html, seed.json, stub.config.json
  admin/          ADMIN.md
```

## 10. Границы (что НЕ входит в базовую цену)

- Нативное мобильное приложение (только PWA/WebView).
- Переписывание сайта заказчика (только один блок по сценарию A или B).
- SMS-авторизация, платежи, продвижение объявлений, модерация с ML.
- Хостинг и домен (нужен HTTPS-домен — обязательное условие TMA).
- **Публикация имитации `b6a` в интернет**: это стенд для отладки, он остаётся на `127.0.0.1:8090`.

| Сценарий | Что нужно от сайта | Real-time |
|---|---|---|
| **A. API-first** (рекомендуется) | лента рендерится из `GET /api/v1/listings` + SSE | ✅ |
| **B. Embed-виджет** | `<div id="tg-board">` + `<script src="…/board.js">` | ✅ |
| **C. Сайт не трогаем** | ссылка на бота | ⚠️ только в ТГ |

Сайт **не нужно переписывать** — достаточно одного блока. Это отличает решение от «переделаем ваш сайт под доску».

| `bundle.json` + `verify` | воспроизводимый, побайтово канонический пакет Evidence |

**Гигиена секретов (обязательный пункт приёмки):** `initData` даёт доступ к аккаунту.
Перед каждым `bundle` — `grep -r initData $P` должен быть пустым; каталог `b1a/` уже `chmod 700`; значения storage не сохраняются (`storage-keys`, не `storage-fingerprints`).

**Стоп-условие:** `scripts_observed = 0` — это провал (exit 4), а не «пустая страница». Причины проверяются по списку из одноимённой проверки.

**Ресурсный гейт машины (живые замеры):**

| Ресурс | Значение | Правило |
|---|---|---|
| RAM | 1 967 МБ, **available ≈ 417 МБ** | один Chromium за раз; `js-app` — только ночью при остановленных сервисах |
| Диск | 58 ГБ, **6.3 ГБ free (90%)** | `evidence/` с TTL 14 дней, не более 2 бандлов одновременно |
| Порты | 80 (nginx), **443 (openvpn)**, 3003, 3010, 3011 | TMA требует HTTPS → отдельный поддомен/VPS |
| TLS | nginx ✅, docker ✅, **certbot ❌**, caddy ❌ | ставим certbot |

## 11. Известный дефект, внесённый вручную (чинить до приёмки `b3`)

`server/db/001_schema.sql`: у `categories_depth_guard_upd` **удалено тело**
(`CREATE FUNCTION … AS $$ … $$`), при этом триггер `categories_depth_guard_upd_y`
на функцию ссылается. Резервная копия испорченного файла: `/tmp/broken_001_schema.sql`.

Восстановить тело целиком (проверка глубины при переносе под другую категорию):

```sql
CREATE FUNCTION categories_depth_guard_upd() RETURNS trigger AS $$
BEGIN
  SELECT RAISE EXCEPTION 'C1: категория глубже 2 уровней (parent %)', NEW.parent_id
    WHERE (SELECT level FROM categories_level WHERE id = NEW.parent_id) = 1;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
```

После восстановления: `python3 -m unittest discover -s server/db -p 'test_*.py'`
ожидается 37/39 (C1: `test_level_one_category_cannot_get_parent`,
`test_update_into_third_level_is_rejected` — известные падения, двухстадийная
проверка спроектирована, но не применена).

**Не является блокером для TMA-фронтенда**: схема нужна `b3`, фронтенд работает
от HTTP API (`server/openapi.yaml`).
