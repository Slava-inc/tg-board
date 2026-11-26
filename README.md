# tg-board — доска объявлений как Telegram Mini App

> **Статус: MVP.** Проект доведён до рабочего сквозного сценария — публикация,
> лента, карточка, модерация — и не рассчитан на продакшен-нагрузку. Ключевые
> упрощения перечислены в разделе [«Ограничения»](#ограничения): в частности,
> подпись `initData` ещё не проверяется, поэтому режим нескольких пользователей
> не подтверждён.

Авито-подобная доска объявлений, которая живёт внутри Telegram: мини-приложение
(подача в 3 шага, лента, карточка, «Мои объявления», очередь модерации) плюс
Board Core — единственный источник правды, из которого читают все клиенты.

**Без сторонних зависимостей.** Сервер — Python 3.12 stdlib (`http.server`,
`sqlite3`, `urllib`), мини-приложение — ванильные HTML/CSS/JS без сборщика.
`pip install` не требуется.

```
        Эталон VIO ──(спецификация)──▶ Board Core (API = источник правды)
                                            │
              ┌─────────────────────────────┼──────────────────────────┐
          TMA (Telegram)               Site Stub                 SSE-поток
        app/ — мини-приложение    /seed/-заглушки сайта   лента обновляется live
```

## Возможности

- **Подача в 3 шага** — заголовок/категория/город/фото → цена/описание →
  контакты и предпросмотр. Фото сжимаются на устройстве (≤1600 px) и грузятся
  в `POST /api/v1/media` до публикации. Черновик переживает закрытие приложения.
- **Лента с фильтрами и поиском** — фильтры пишутся в URL, поэтому ссылку можно
  переслать.
- **Карточка объявления** — галерея, контакт продавца, жалоба.
- **Мои объявления** — правка, снятие с публикации и восстановление.
- **Модерация** — очередь проверки, одобрение/отклонение с причиной.
- **Real-time** — `GET /api/v1/events` (SSE), в том числе с `Last-Event-ID`.
- **Бот** — `/start`, deep-link `/start listing_<id>` на конкретное объявление,
  кнопка меню «Доска».

## Быстрый старт (стенд, без Telegram)

```bash
git clone https://github.com/Slava-inc/tg-board.git
cd tg-board

sh tools/stand-up.sh        # БД + API :8090 + headless Chromium
```

Открыть <http://127.0.0.1:8090/>. Стенд работает с анонимной записью и
модератором без входа — он нужен для смоук-проверки, **не для показа в Telegram**.

Требования: `python3` (3.12), для стенда — ImageMagick (`convert`) и Chromium из
Playwright (`/root/.cache/ms-playwright`).

## Запуск в Telegram

Нужен публичный HTTPS-адрес: Telegram не открывает `http://` и `127.0.0.1`.
Пошаговая инструкция — **[admin/ADMIN.md](admin/ADMIN.md)**, коротко:

```bash
cp .env.example .env.local && chmod 600 .env.local   # BOT_TOKEN, BOT_USERNAME, MODERATORS
sh tools/tunnel-up.sh start     # ngrok → адрес пишется в .env.local как WEBAPP_URL
sh tools/tunnel-up.sh check     # должно закончиться "OK: <домен> пригоден"
python3 server/serve.py         # Board Core + статика на 127.0.0.1:8090
cd server && python3 -m bot.handlers --setup   # меню и команды бота
python3 -m bot.handlers                        # long polling
```

`python3 -m bot.handlers` (с `--setup` и без) запускается **из `server/`**:
только оттуда Python находит пакет `bot`. `serve.py` и бот работают до `Ctrl+C`,
поэтому удобнее держать их в разных терминалах: `cd server` в одной строке
влияет на следующую, и повторный `cd server` ответит `No such file or directory`.

Два подводных камня, на которых легко потерять время:

- `OSError: [Errno 98] Address already in use` — порт `8090` уже занят, почти
  всегда **прошлым** запуском: `ps -eo pid,etime,args | grep serve.py` покажет
  его и время работы. Новый сервер поверх старого не нужен; перезапускайте
  (`kill <pid>`, затем `python3 server/serve.py …` с теми же флагами), только
  если меняли код;
- `ошибка: не задан BOT_TOKEN` при заполненном `.env.local` — значит, в файле
  строка `BOT_TOKEN=` без значения. Проверить, что реально читается:
  `cd server && python3 -c "from core.dotenv import load_env_file as l; print({k: len(v) for k, v in l().items()})"`
  — пустое значение даст `0`.

`WEBAPP_URL` руками не пишется: адрес ngrok меняется при каждом запуске, и
вчерашний домен даёт бота, который ведёт в пустоту.

## Конфигурация

Все секреты — только в `.env.local` (в git не попадает). Переменная окружения
важнее файла, поэтому разовая подмена работает без правки:

```sh
WEBAPP_URL=http://127.0.0.1:8090 python3 -m bot.handlers --setup
```

| Переменная | Зачем |
|---|---|
| `BOT_TOKEN` | бот и меню мини-приложения (@BotFather) |
| `BOT_USERNAME` | ссылки `t.me/<бот>?start=listing_<id>` |
| `WEBAPP_URL` | публичный HTTPS-адрес; пишет `tools/tunnel-up.sh` |
| `MODERATORS` | telegram_id модераторов через запятую |
| `DB_PATH`, `MEDIA_ROOT` | где лежат БД и фото |

## API

Контракт — [server/openapi.yaml](server/openapi.yaml) (собирается из
`openapi.part-*.yaml`), модель данных и инварианты — [server/DATA-MODEL.md](server/DATA-MODEL.md).

| Метод | Путь | Назначение |
|---|---|---|
| `GET` | `/api/v1/listings` | лента: фильтры, поиск, курсор |
| `POST` | `/api/v1/listings` | публикация (нужен `initData`) |
| `GET` | `/api/v1/listings/{id}` | карточка |
| `PATCH` | `/api/v1/listings/{id}` | правка |
| `POST` | `/api/v1/listings/{id}/restore` | восстановление |
| `POST` | `/api/v1/listings/{id}/contact` | контакт продавца |
| `POST` | `/api/v1/media` | загрузка фото |
| `GET` | `/api/v1/categories`, `/api/v1/cities` | справочники |
| `GET` | `/api/v1/my/listings` | «Мои объявления» |
| `GET` | `/api/v1/events` | SSE-поток событий |
| `GET` | `/api/v1/health` | статус, в том числе `anonymousWrite` |

## Тесты

```bash
python3 -m unittest discover -s server/db  -p 'test_*.py'   # 39 — инварианты схемы
python3 -m unittest discover -s server/bot -p 'test_*.py'   # 13 — бот
node tools/smoke-app.mjs http://127.0.0.1:8090/             # смоук TMA вживую
```

Смоук открывает приложение в headless Chromium через CDP и проходит сквозной
сценарий: лента → карточка → подача с фото → успех → правка → архив →
восстановление → очередь модерации. Он рассчитан на стенд (`tools/stand-up.sh`):
на `server/serve.py` без `--allow-anonymous-write` запись отвечает `401`, и это
ожидаемо.

## Структура

```
app/                мини-приложение: index.html, app.js, styles.css
server/
  serve.py          запуск Board Core + статика
  core/             API, схема, dotenv, SSE
  db/               схема PostgreSQL + транслятор в SQLite, тесты инвариантов
  bot/              бот: /start, deep-link, меню
  stub/seed.py      генератор данных стенда
  openapi.yaml      контракт API
tools/              стенд, туннель, смоук, вспомогательные скрипты
docs/               требования и UX-спека
admin/ADMIN.md      запуск и тест в Telegram
evidence/           доказательства по шагам: логи прогонов, схемы, разборы багов
plans/              план реализации
```

## Ограничения

Это MVP: ниже — что сознательно упрощено и что нужно сделать перед продакшеном.

- **Подпись `initData` не проверяется** (`server/core/auth.py`, шаг `b5`). API
  требует заголовок `Authorization: Bearer <initData>`, но HMAC не сверяет —
  все записи идут от одного пользователя стенда. Это следующий шаг, и до него
  проект нельзя считать многопользовательским.
- Тесты схемы идут на SQLite: PostgreSQL в окружении нет. За PostgreSQL
  остаются транзакционные блокировки и `tsvector`-поиск (см.
  [evidence/b3](evidence/b3/README.md)).
- `tools/tunnel-up.sh` рассчитан на ngrok; для продакшена его заменяет
  nginx + certbot.
- Медиа в репозитории нет: фото-заглушки генерирует `tools/stand-up.sh`.
