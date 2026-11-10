# ADMIN: запуск доски и тест в Telegram

Инструкция для того, кто первым открывает мини-приложение в Telegram. Шаги
проверены на этой машине 2026-11-03: туннель ngrok, `server/serve.py`,
`tools/tunnel-up.sh check` → `OK`.

## 0. Что понадобится

| Что | Где взять | Зачем |
|---|---|---|
| `BOT_TOKEN` | @BotFather → `/newbot` | бот и меню мини-аппа |
| `BOT_USERNAME` | @BotFather отдаёт при создании | ссылка `t.me/<бот>?start=listing_<id>` |
| HTTPS-домен | `tools/tunnel-up.sh` (ngrok) | Telegram не открывает `http://` и `127.0.0.1` |
| tg-id модератора | @userinfobot | кто разбирает очередь проверки |

## 1. Переменные

Секреты — только в `.env.local` (`chmod 600`, в git не попадает). Минимум:

```sh
BOT_TOKEN=123456789:AA...
BOT_USERNAME=board_bot
MODERATORS=123456789            # через запятую, если модераторов несколько
DB_PATH=/var/lib/tg-board/board.db
MEDIA_ROOT=/var/lib/tg-board/media
```

`WEBAPP_URL` руками не пишется — его выставляет `tools/tunnel-up.sh start`:
адрес ngrok меняется при каждом запуске, и вписанный вручную вчерашний домен
даёт бота, который ведёт в пустоту.

## 2. База

```sh
sh tools/stand-up.sh            # пересоздаёт БД стенда и поднимает стенд :8090
```

`stand-up.sh` — **стенд** (анонимная запись, модератор без входа). Для теста в
Telegram нужен `server/serve.py` (шаг 4): там анонимной записи нет.

## 3. HTTPS-адрес

```sh
sh tools/tunnel-up.sh start     # печатает домен, пишет WEBAPP_URL в .env.local
sh tools/tunnel-up.sh check     # статика, API, telegram-web-app.js, SSE
```

`check` обязан закончиться строкой `OK: <домен> пригоден для мини-приложения`.
Если падает на SSE — прокси буферизует поток, и лента «не обновляется».

## 4. Сервер

```sh
python3 server/serve.py --db /var/lib/tg-board/board.db
```

В логе должно быть:

```
Board Core: https://<домен> (слушает 127.0.0.1:8090)
  origin: https://<домен>
  вход: заголовок Authorization: Bearer <initData>; подпись пока не проверяется (b5)…
```

Строки `ВНИМАНИЕ: BOT_TOKEN не задан` и `MODERATORS не задан` означают, что
дальше идти бессмысленно: без токена бот не настроится, без `MODERATORS` никто
не увидит очередь.

## 5. Бот

```sh
cd server && python3 -m bot.handlers --setup   # меню и команды, без опроса
cd server && python3 -m bot.handlers           # long polling
```

Настройки бот читает из того же `.env.local`, что и `serve.py` (`core/dotenv.py`):
`BOT_TOKEN`, `BOT_USERNAME`, `WEBAPP_URL`. Отдельно передавать их не нужно —
переменная окружения с тем же именем приоритетнее файла, так что разовая подмена
работает без правки файла:

```sh
cd server && WEBAPP_URL=http://127.0.0.1:8090 python3 -m bot.handlers --setup
```

Первый запуск делает `setChatMenuButton` (кнопка «Доска» слева от поля ввода) и
`setMyCommands` (`/start`, `/new`, `/help`). В логе — `бот настроен: @<бот> → <домен>`.

**Если в логе `HTTP 409 … while webhook is active`** — на токене остался вебхук от
прошлой настройки (например, бота уже подключали к другому сервису), и long polling
с ним невозможен. Снять:

```sh
TOKEN=$(grep '^BOT_TOKEN=' .env.local | cut -d= -f2-)
curl -s "https://api.telegram.org/bot$TOKEN/deleteWebhook"
```

После этого **перезапустить бота**: работающий процесс уже вышел из `getUpdates` и сам
не восстановится. Проверить, что вебхука нет:

```sh
curl -s "https://api.telegram.org/bot$TOKEN/getWebhookInfo"   # "url": ""
```

Проверка в Telegram:

1. `/start` → ответ с кнопкой «Открыть доску»;
2. кнопка «Доска» слева от поля ввода → открывается лента;
3. на объявлении «Написать продавцу» → приходит `/start listing_<id>` → кнопка
   «Открыть объявление» ведёт в карточку.

## 6. Что на этом шаге ещё не работает

| Ограничение | Следствие на тесте | Когда закрывается |
|---|---|---|
| подпись `initData` не проверяется | **все записи идут от одного пользователя**: «Мои» показывает чужие объявления, автор правки — всегда один | `b5` (`server/core/auth.py`) |
| роль модератора — по `MODERATORS` | очередь видит только указанный tg-id, остальные получат `403` | так и задумано |
| нет rate-limit | частые нажатия не ограничены; дубли подачи возможны (клиент не шлёт `Idempotency-Key`) | `b5` |
| одно соединение SQLite на все потоки | при 3+ одновременных клиентах и открытом SSE возможны задержки | `b5` |
| телефон не расшифровывается | в контакте только `phoneDeclared` | `b5` |

Поэтому тест в чате — это проверка **сценариев и интерфейса**, а не приёмка
многопользовательской работы.

## 6.1. Найденная и исправленная ошибка C1 (запись 2026-11-09)

Два теста `server/db/test_invariants.py` падали, и причина оказалась не в тестах,
а в схеме: триггеры пометки `has_children` ставили флаг **вставляемой строке**
(`WHERE id = NEW.id`) вместо её **родителя** (`WHERE id = NEW.parent_id`). В
результате флаг «у меня есть подкатегории» носил сам ребёнок, а у настоящего
родителя он оставался `0` — и `categories_children_guard_upd` пропускал перенос
узла с детьми под другую категорию, то есть разрешал **третий уровень**.

Что сделано:

* `001_schema.sql`: `categories_has_children_mark` и `categories_has_children_upd`
  теперь пишут `WHERE id = NEW.parent_id`; рядом — комментарий, почему именно так;
* `test_invariants.py`: `test_update_into_third_level_is_rejected` объявлял
  родителя 10 **корнем**, и перенос 11 под него давал законный второй уровень —
  тест требовал отказа там, где нарушения нет; теперь 10 стоит на втором уровне;
* `test_invariants.py`: в ожидаемый набор триггеров добавлен
  `categories_children_guard_upd_y` (стадия 2 проверки переноса) — тест миграции
  падал именно из-за его отсутствия в списке.

Итог: `python3 -m unittest db.test_invariants bot.test_bot` → **52 теста, OK**.

Проверка руками, если понадобится повторить:

```sh
cd server
python3 -m unittest db.test_invariants bot.test_bot     # 52 теста
cd .. && timeout 240 sh tools/stand-up.sh               # стенд + seed
node tools/smoke-app.mjs http://127.0.0.1:8090/         # SMOKE OK
```

## 7. Частые отказы

| Симптом | Причина | Что делать |
|---|---|---|
| TMA не открывается, «URL not valid» | `WEBAPP_URL` не HTTPS или не совпадает с доменом | `tools/tunnel-up.sh check` |
| белый экран, в консоли `401` | страница открыта вне Telegram (нет `initData`) | открывать из чата бота |
| лента есть, записи нет | сервер поднят `dev-server.py` **без** анонимной записи, но и без `initData` | открывать из Telegram |
| `409 listing_not_published` | объявление ещё на проверке | провести модерацию (`MODERATORS`) |
| `409 already_reported` | повторная смена жалобы на то же объявление | смоук на «грязной» БД не идемпотентен: `sh tools/stand-up.sh` |
| SSE не идёт через туннель | прокси без `X-Accel-Buffering: no` | nginx: `proxy_buffering off;` |
| после перезапуска ngrok бот ведёт на старый домен | `.env.local` не обновлён | `sh tools/tunnel-up.sh start` и перезапустить `serve.py` и бота |
| `401 Пользователь не найден.` на запись | в БД нет ни одного пользователя (создали схему без сида) | `python3 server/stub/seed.py --db <путь> --listings 20` |
| `422 Категория не найдена` / `Город не найден` | справочники пусты — та же причина | тот же сид |
| `Address already in use` при старте `serve.py` | на :8090 уже висит стенд `dev-server.py` | `pkill -f tools/dev-server.py` |
| бот: `error: не задан WEBAPP_URL` | запуск без `.env.local` в корне проекта, либо файл не читается | проверить, что `.env.local` есть и в нём `WEBAPP_URL`; бот читает его сам (`core/dotenv.py`) |
| бот: `HTTP 409 … while webhook is active` | на токене висит чужой/старый вебхук | `deleteWebhook` + **перезапуск** бота (раздел 5) |
| бот: `getMe: сеть недоступна (timed out)` в логе, но `curl` к `api.telegram.org` отвечает | разовый таймаут на старте — процесс завершается | просто запустить снова |
