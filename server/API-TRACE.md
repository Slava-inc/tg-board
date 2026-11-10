# API-TRACE — трассировка контракта Board Core (блок `b2`)

**Файл контракта:** `server/openapi.yaml` (собирается из `server/openapi.head.yaml`,
`server/openapi.part-paths.yaml`, `server/openapi.part-moderation.yaml`,
`server/openapi.part-components.yaml`, `server/openapi.part-schemas.yaml`).

```sh
python3 server/build_openapi.py                 # собрать + проверки ($ref, operationId, теги, пример у каждого 2xx)
python3 server/build_openapi.py --check         # только проверить собранный файл
/tmp/oasvenv/bin/openapi-spec-validator server/openapi.yaml          # официальный валидатор OpenAPI 3.1
/tmp/oasvenv/bin/python server/check_examples.py                     # каждый пример против своей схемы
python3 server/lint_yaml_scalars.py             # ловит «: » в plain-scalar (ломает YAML)
```

Проверено 2026-11-03: 15 путей, 18 операций, 41 `$ref` — все разрешаются;
`openapi-spec-validator` → `OK`; примеров 22, все проходят собственную схему
(`check_examples.py` → `ошибок: 0`). Зависимости для двух внешних проверок стоят
в отдельном venv: `python3 -m venv /tmp/oasvenv && /tmp/oasvenv/bin/pip install
openapi-spec-validator jsonschema`.

Что эти проверки **уже поймали** (и почему они не декоративные):

| Найдено | Как проявлялось бы в рантайме |
|---|---|
| `GET /listings` отдавал `ListingPage`, элементы которой не проходили `Listing` (нет `status`, `photos`) | клиент ленты падал бы на первом же реальном ответе |
| `mode: chat` в примере при `enum [telegram, phone]` | сервер отвергал бы собственный пример из документации |
| дубль `parameters`/`post` в `/contact`, дубль `401/403/404` в `/stats` | YAML молча оставлял последний ключ — часть ответов терялась |
| `examples` в `/cities` висели на уровне `content`, а не `application/json` | примеры не отображались в документации и не проверялись |
| 10 ответов `2xx` без примеров | нечего было проверять — расхождения схем копились бы незамеченными |

## 1. Критерий `b2` и честная оговорка

Критерий в плане: «`openapi.yaml` валиден, каждый endpoint трассируется к `page.json`».

- «Валиден» — выполнено (см. выше).
- «Трассируется к `page.json`» — **выполнено частично и осознанно**: `page.json`
  эталона ещё не снят, потому что `b1a` отложен (нет канала входа в Telegram).
  Поэтому трассировка идёт **вперёд** — к требованию UX-SPEC / SITE_REQUIREMENTS,
  а обратная привязка к форме эталона помечена как `ждёт b1a`. Это не обход
  критерия, а его продолжение: как только появится `page.json`, колонка
  «Форма эталона» заполняется, а расхождения правятся в контракте, а не в отчёте.

## 2. Таблица трассировки

| # | Операция | Метод и путь | Требование | Форма эталона |
|---|---|---|---|---|
| 1 | `listListings` | `GET /api/v1/listings` | UX-SPEC `E1`, `E1-B1`, `E1-B2`, `E7-1`–`E7-4`, `R-3`; SITE_REQ A (лента сайта) | ждёт `b1a` |
| 2 | `createListing` | `POST /api/v1/listings` | UX-SPEC `E4`, `E4-S3`, `E4-S5`; ТЗ «подача объявления» | ждёт `b1a` |
| 3 | `getListing` | `GET /api/v1/listings/{id}` | UX-SPEC `E2`, `E2-B1`, `E2-8`; SITE_REQ S7 (`og`-разметка) | ждёт `b1a` |
| 4 | `updateListing` | `PATCH /api/v1/listings/{id}` | UX-SPEC `E6-3` | реализовано в `b6a`-подмножестве: правка контента возвращает `pending`; правка контактов статус не меняет |
| 5 | `archiveListing` | `DELETE /api/v1/listings/{id}` | UX-SPEC `E6-4`, `E2-B2` | реализовано в `b6a`-подмножестве: `archived` вместо удаления; `pending` → `409 status_conflict` (`L5`) |
| 5a | `restoreListing` | `POST /api/v1/listings/{id}/restore` | UX-SPEC `E6-4` | реализовано в `b6a`-подмножестве: `archived` → `pending` |
| 6 | `contactSeller` | `POST /api/v1/listings/{id}/contact` | UX-SPEC `E3-1`, `E3-2`, `E2-6`; архитектура: телефон только в Telegram | ждёт `b1a` |
| 7 | `registerView` | `POST /api/v1/listings/{id}/views` | UX-SPEC `E6-2` | ждёт `b1a` |
| 8 | `listMyListings` | `GET /api/v1/my/listings` | UX-SPEC `E6`, `E6-1`, `E6-5` | реализовано в `b6a`-подмножестве: свой список со `status`/`rejectionReason`; без `initData` — `401` |
| 9 | `uploadMedia` | `POST /api/v1/media` | UX-SPEC `E4-S4`, `E4-S1` | ждёт `b1a` |
| 10 | `listCategories` | `GET /api/v1/categories` | UX-SPEC `E7-1`, `E4` шаг 1 | ждёт `b1a` |
| 11 | `listCities` | `GET /api/v1/cities` | UX-SPEC `E7-1`, `E4` шаг 1 | ждёт `b1a` |
| 12 | `streamEvents` | `GET /api/v1/events` (SSE) | UX-SPEC §4.1, `R-1`, `R-2`; SITE_REQ A/B realtime | ждёт `b1a` (`websocket-shapes`) |
| 13 | `getListingStats` | `GET /api/v1/stats/listings/{id}` | UX-SPEC `E6-2` | ждёт `b1a` |
| 14 | `listModerationQueue` | `GET /api/v1/moderation/queue` | UX-SPEC `E6-1` (`pending`), N4 | нет в эталоне (`[вне эталона]`) |
| 15 | `moderateListing` | `POST /api/v1/moderation/listings/{id}` | UX-SPEC `E6-1`, N4 | нет в эталоне |
| 16 | `reportListing` | `POST /api/v1/moderation/reports` | UX-SPEC `E2-6` | реализовано в `b6a`-подмножестве: `204`; повторная жалоба — `409`; причина вне перечня — `422` |
| 17 | `health` | `GET /api/v1/health` | SITE_REQ S8 (проверка доступности API/сайта), деплой `b8` | — |

## 3. Решения, которые нельзя потом «забыть»

| # | Решение | Почему так |
|---|---|---|
| D1 | Модерация есть в базовом контракте (`pending` по умолчанию) | без неё объявление с чужим телефоном попадает на сайт сразу; очередь полуавтоматическая, без ML (N4) |
| D2 | `listing.created` публикуется при **одобрении**, а не при создании | клиент на сайте не должен видеть непроверенное; в TMA автор видит свой `pending` через `GET /my/listings` |
| D3 | Телефон не входит в публичную проекцию `Seller` никогда | утечка в DOM/кэш/Google — необратима; контакт отдаёт только `contactSeller` после явного действия |
| D4 | `price: null` возможен только при `priceNegotiable: true` | иначе «0» и «Договорная» неразличимы (`E1-B6`) |
| D5 | Пагинация курсорная, `nextCursor` непрозрачен | бесконечная лента (`E1-B2`) не должна «съезжать» при вставке новых объявлений |
| D6 | `POST /views` идемпотентен и возвращает `204` всегда | счётчик не должен блокировать открытие карточки; дедупликация на сервере |
| D7 | SSE отдаёт `X-Accel-Buffering: no` | nginx по умолчанию буферизует поток → задержка realtime ломает приёмку `< 3 с` |
| D8 | `Problem` (`application/problem+json`) с полем `code` | клиент ветвится по `code`, а текст для пользователя — русский (P2) |
| D9 | Сайт читает публичные эндпоинты анонимно | иначе сценарий A/B требует логина на сайте, а его нет (SITE_REQ §0) |
| D10 | `url` карточки собирает сервер | у TMA, сайта и PWA разные хосты, а ссылка в `og` и при пересылке должна быть одна |
| D11 | Лента отдаёт `ListingCard`, а не `Listing` с опциональными полями | карточка показывает 1 фото и «N фото» (`E1-S3`); отдельная схема не даёт ленте тихо потянуть `description` и все `photos` |
| D12 | `components.examples` — единый источник карточек-примеров (`ListingActive`, `ListingPending`) | одна карточка стоит в 4 ответах; копии расходятся, и документация начинает противоречить контракту |
| D13 | Примеры проверяются скриптом, а не глазами | контракт без проверенных примеров «валиден» формально: схемы проверяются, а данные в них — нет |
| D14 | Переходы статусов объявления — не «что удобно клиенту», а `L5` схемы БД | `pending → archived` запрещён триггером; поэтому `DELETE` для непроверенного объявления отвечает `409 status_conflict`, а не делает вид, что снял |

## 4. Что проверится дальше

| Блок | Что проверит |
|---|---|
| `b3` | схема БД покрывает все `required`-поля схем `ListingCreate`/`Listing`; hub событий эмитит ровно три типа |
| `b5` | рантайм-проверка: ответы валидируются этой же схемой на каждом тесте |
| `b6a` | `GET /api/v1/events` виден в `network.requests`; объявление появляется на стенде < 3 с |
| `b1a` | колонка «Форма эталона» заполняется из `page.json` → `json-body-shapes` |
