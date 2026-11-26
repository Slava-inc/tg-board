#!/bin/sh
# Поднимает HTTPS-адрес для Telegram Mini App над локальным Board Core.
#
#   tools/tunnel-up.sh start          # ngrok → печатает WEBAPP_URL и пишет его в .env.local
#   tools/tunnel-up.sh url            # только текущий адрес (пусто, если туннеля нет)
#   tools/tunnel-up.sh check [URL]    # доступность API, статики и SSE снаружи
#   tools/tunnel-up.sh stop
#
# Зачем отдельный скрипт: мини-апп Telegram не открывается по http и по
# `127.0.0.1` — нужен публичный HTTPS-домен. Адрес ngrok меняется при каждом
# запуске, поэтому он не «настраивается один раз», а **читается из API ngrok** и
# попадает в `.env.local`; руками его переписывать нельзя — на этом легко
# получить бота, который ведёт на вчерашний домен.
#
# nginx+certbot (план §6 R6) заменяет этот скрипт целиком: `check` проверяет
# любой домен, не только туннельный.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PORT=${PORT:-8090}
NGROK_API=${NGROK_API:-http://127.0.0.1:4040/api/tunnels}
ENV_FILE="$ROOT/.env.local"
LOG=${TUNNEL_LOG:-/tmp/ngrok-tg-board.log}

die() { printf '%s\n' "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

# Адрес туннеля из локального API ngrok. `python3` здесь вместо `jq`: jq в
# окружении может отсутствовать, а python3 нужен всё равно (сервер и бот).
current_url() {
  [ -f "$ENV_FILE" ] && URL_FROM_ENV=$(sed -n 's/^WEBAPP_URL=//p' "$ENV_FILE" 2>/dev/null | tail -1)
  python3 - "$NGROK_API" <<'PY' 2>/dev/null || true
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=2) as r:
        data = json.load(r)
except Exception:
    sys.exit(0)
for tunnel in data.get("tunnels", []):
    url = tunnel.get("public_url", "")
    if url.startswith("https://"):
        print(url)
        break
PY
}

write_env() {
  url=$1
  # Перезапись только строки WEBAPP_URL: BOT_TOKEN и прочее не трогаем.
  if [ -f "$ENV_FILE" ]; then
    tmp="$ENV_FILE.tmp"
    grep -v '^WEBAPP_URL=' "$ENV_FILE" > "$tmp" || true
    printf 'WEBAPP_URL=%s/\n' "$url" >> "$tmp"
    mv "$tmp" "$ENV_FILE"
  else
    printf 'WEBAPP_URL=%s/\n' "$url" > "$ENV_FILE"
  fi
  chmod 600 "$ENV_FILE"
}

start() {
  have ngrok || die "ngrok не установлен: поставьте его или используйте nginx+certbot"
  url=$(current_url)
  if [ -n "$url" ]; then
    printf 'туннель уже работает: %s\n' "$url"
  else
    # `--host-header=rewrite` обязателен: без него ngrok отдаёт чужой Host, и
    # `http.server` не мешает (он Host не проверяет), но обратные прокси с
    # белым списком хостов — мешают. С rewrite поведение одинаково везде.
    setsid nohup ngrok http "$PORT" --host-header=rewrite --log=stdout \
      >"$LOG" 2>&1 &
    i=0
    while [ "$i" -lt 40 ]; do
      sleep 0.5
      url=$(current_url)
      [ -n "$url" ] && break
      i=$((i + 1))
    done
    [ -n "$url" ] || die "ngrok не поднялся за 20 с; лог: $LOG"
    printf 'туннель поднят: %s\n' "$url"
  fi
  write_env "$url"
  printf 'WEBAPP_URL записан в %s (chmod 600)\n' "$ENV_FILE"
  printf 'дальше: BOT_TOKEN=... python3 -m bot.handlers   (из каталога server/)\n'
}

stop() {
  if have ngrok; then
    pkill -f "ngrok http $PORT" 2>/dev/null && printf 'туннель остановлен\n' || printf 'туннель не запущен\n'
  fi
}

check() {
  url=${1:-$(current_url)}
  [ -n "$url" ] || die "адрес неизвестен: запустите 'tools/tunnel-up.sh start' или передайте URL"
  url=${url%/}
  printf 'проверяю %s\n' "$url"

  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 "$url/" || true)
  [ "$code" = "200" ] || die "статика: HTTP $code (ожидался 200)"
  printf '  статика /            → 200\n'

  health=$(curl -sS --max-time 15 "$url/api/v1/health" || true)
  printf '%s' "$health" | grep -q '"status": *"ok"' \
    || die "API: неожиданный ответ health: ${health:-<пусто>}"
  printf '  API /api/v1/health   → %s\n' "$health"

  # Тот ли это сервер: у уже запущенного туннеля домен мог остаться от прошлого
  # запуска (ngrok живёт после падения сервера), и `check` тогда показывал бы
  # чужой процесс. `events` на этом порту и через туннель обязаны совпадать.
  local_events=$(curl -sS --max-time 10 "http://127.0.0.1:$PORT/api/v1/health" \
    | sed -n 's/.*"events": *\([0-9]*\).*/\1/p' || true)
  remote_events=$(printf '%s' "$health" | sed -n 's/.*"events": *\([0-9]*\).*/\1/p')
  if [ -n "$local_events" ] && [ -n "$remote_events" ] \
      && [ "$local_events" != "$remote_events" ]; then
    die "туннель ведёт не на :$PORT (событий локально $local_events, через туннель $remote_events)"
  fi
  printf '  туннель → порт %s   → да\n' "$PORT"

  # Клиент обязан грузить мост Telegram: без него `window.Telegram` пуст и
  # мини-апп считает себя веб-версией. Страница скачивается в файл, а не идёт
  # пайпом в `grep -q`: `grep -q` выходит на первом совпадении и обрывает curl
  # (SIGPIPE → `curl: (22/23)`, а с `pipefail` — ещё и код 141). Файл ещё и
  # надёжнее: на `grep -q` по одному большому буферу GNU grep может ответить
  # «нет совпадения», хотя оно есть.
  page=$(mktemp)
  trap 'rm -f "$page"' EXIT INT TERM
  curl -sS --max-time 15 -o "$page" "$url/" || die "статика /: curl не смог скачать страницу"
  grep -q 'telegram-web-app.js' "$page" \
    || printf '  ВНИМАНИЕ: в index.html нет telegram-web-app.js\n'
  rm -f "$page"
  printf '  bridge telegram-web-app.js → есть\n'

  # SSE: три секунды потока; ждём `: connected`, иначе прокси буферизует.
  sse=$(curl -sS -N --max-time 3 "$url/api/v1/events" 2>/dev/null | head -c 200 || true)
  printf '%s' "$sse" | grep -q 'connected' \
    || die "SSE: поток не открылся. Прокси буферизует ответ (нужен X-Accel-Buffering=no и http/1.1 chunked)"
  printf '  SSE /api/v1/events   → поток открыт\n'

  printf 'OK: %s пригоден для мини-приложения\n' "$url"
}

action=${1:-start}
shift 2>/dev/null || true

case "$action" in
  start) start ;;
  url)   current_url ;;
  check) check "${1:-}" ;;
  stop)  stop ;;
  *)     die "использование: $0 {start|url|check [URL]|stop}" ;;
esac
