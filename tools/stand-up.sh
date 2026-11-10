#!/bin/sh
# Поднимает стенд для смоук-проверки: БД, API со статикой, headless Chromium.
#
#   sh tools/stand-up.sh          # поднять / перезапустить
#
# Скрипт идемпотентен: старые процессы гасятся, БД пересоздаётся из сида,
# фото-заглушки генерируются заново только если их нет.
set -e
cd "$(dirname "$0")/.."

DB=/tmp/board.db
CHROME=/root/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome

pkill -f 'tools/dev-server.py' 2>/dev/null || true
pkill -f 'remote-debugging-port=9333' 2>/dev/null || true
sleep 1

python3 server/stub/seed.py --db "$DB" --listings "${LISTINGS:-60}" >/dev/null

mkdir -p media/seed
python3 - "$DB" <<'EOF'
import sqlite3, subprocess, pathlib, sys
rows = sqlite3.connect(sys.argv[1]).execute("SELECT path FROM listing_photos").fetchall()
colors = ["#c9d6e4", "#dfe4c9", "#e4d5c9", "#d5c9e4", "#c9e4dc"]
for i, (p,) in enumerate(rows):
    dest = pathlib.Path("media") / p
    if dest.exists():
        continue
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["convert", "-size", "640x480",
                    "gradient:" + colors[i % len(colors)] + "-white",
                    "-gravity", "center", "-pointsize", "28", "-fill", "#5b6b7c",
                    "-annotate", "0", "tg-board", str(dest)], check=True)
print(f"фото-заглушек: {len(rows)}")
EOF

nohup python3 tools/dev-server.py >/tmp/dev.log 2>&1 &
nohup "$CHROME" --headless --no-sandbox --disable-gpu \
  --remote-debugging-port=9333 --user-data-dir=/tmp/chr-smoke about:blank \
  >/tmp/chrome.log 2>&1 &

for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  api=$(curl -s -o /dev/null -m 2 -w '%{http_code}' http://127.0.0.1:8090/api/v1/health || true)
  cdp=$(curl -s -o /dev/null -m 2 -w '%{http_code}' http://127.0.0.1:9333/json/version || true)
  [ "$api" = "200" ] && [ "$cdp" = "200" ] && break
  sleep 0.5
done
echo "api=$api cdp=$cdp"
