#!/usr/bin/env bash
# Съёмка эталона VIO изнутри (блок b1a) — одной командой.
#
# Отделяет то, что требует человека (вход в Telegram), от того, что делается
# автоматически: вход выполняете вы в браузере, всё остальное — этот скрипт.
#
# Использование:
#   tools/capture-b1a.sh log      # что видит браузер прямо сейчас (совет: перед входом и после)
#   tools/capture-b1a.sh qr       # PNG со страницей входа Telegram (для сканирования телефоном)
#   tools/capture-b1a.sh capture  # полная съёмка: targets -> web-bundle -> inspect-page -> bundle -> verify
#
# Почему --allowed-origins не «настоящий»: origin эталона неизвестен до входа, а флаг
# обязателен. Он служит префиксом URL для фильтра таргетов (src/browser.js:142),
# поэтому `https://` = «любая https-страница». После входа подставьте фактический
# origin в ALLOWED — тогда в снимок не попадут посторонние вкладки.
set -Eeuo pipefail

CDP="${CDP:-http://127.0.0.1:9333}"
P="${P:-/home/deepseekclaw/projects/tg-board/evidence/b1a}"
REAKIT="${REAKIT:-/home/deepseekclaw/reakit/bin/reakit.js}"
SHOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/shot.mjs"
# Префикс URL для фильтра таргетов. `https://` — все https-страницы.
ALLOWED="${ALLOWED:-https://}"
SECTIONS="${SECTIONS:-json-body-shapes,websocket-shapes,storage-keys,accessibility-text}"
OBS_MS="${OBS_MS:-5000}"

mkdir -p "$P"

# reakit печатает JSON в stdout; сохраняем его и показываем сводку человеку.
run_reakit() {
  local name=$1 out=$2
  shift 2
  node "$REAKIT" "$@" >"$out" 2>"$out.err" || {
    local code=$?
    echo "ПРОВАЛ: reakit $name (exit $code)" >&2
    # 4 = verify не принял прогон — это результат съёмки, а не сбой скрипта.
    [ "$code" -eq 4 ] && return 4
    head -c 800 "$out.err" >&2 || true
    return "$code"
  }
}

# Выбор таргета эталона: первая страница https, не Telegram Web и не пустая.
pick_target() {
  node -e '
    const fs = require("node:fs");
    const raw = fs.readFileSync(process.argv[1], "utf8");
    let doc;
    try { doc = JSON.parse(raw); } catch { console.error("targets.json не разобран"); process.exit(2); }
    const list = doc.targets ?? doc.normalized_result?.targets ?? [];
    const pages = list.filter((t) => t && (t.type === "page" || t.type === undefined) && t.url);
    const NOT_REFERENCE = [
      "web.telegram.org",     // клиент Telegram, а не само мини-приложение
      "chrome-error://", "about:blank", "devtools://", "chrome://",
    ];
    const scored = pages
      .filter((t) => !NOT_REFERENCE.some((bad) => String(t.url).includes(bad)))
      .map((t) => ({ id: t.id ?? t.targetId, url: t.url }));
    if (!scored.length) { console.error("нет подходящего таргета; открытые: " + pages.map((p) => p.url).join(" | ")); process.exit(2); }
    console.log(scored[0].id);
    console.error("выбран таргет: " + scored[0].url);
  ' "$1"
}

case "${1:-log}" in
  log)
    # Текстовый срез всех вкладок: нужно, чтобы понять состояние до/после входа.
    node "$SHOT" "${CDP##*:}" /tmp/b1a-now.png "${2:-}" 2>&1 | head -60
    ;;

  qr)
    node "$SHOT" "${CDP##*:}" "$P/login-qr.png" "${2:-web.telegram.org}" --qr 2>&1 | head -40
    echo "PNG: $P/login-qr.png"
    ;;

  capture)
    echo "== 1/5 targets =="
    run_reakit targets "$P/targets.json" targets \
      --cdp-endpoint "$CDP" --allowed-origins "$ALLOWED" --out "$P/targets.json"
    TARGET_ID=$(pick_target "$P/targets.json")
    echo "target-id: $TARGET_ID"
    echo "$TARGET_ID" >"$P/target-id.txt"

    echo "== 2/5 web-bundle =="
    run_reakit web-bundle "$P/web.json" web-bundle \
      --cdp-endpoint "$CDP" --target-id "$TARGET_ID" --allowed-origins "$ALLOWED" \
      --observation-ms "$OBS_MS" --out "$P/web.json"

    echo "== 3/5 inspect-page =="
    run_reakit inspect-page "$P/page.json" inspect-page \
      --cdp-endpoint "$CDP" --target-id "$TARGET_ID" --allowed-origins "$ALLOWED" \
      --sections "$SECTIONS" --observation-ms "$OBS_MS" --out "$P/page.json"

    echo "== 4/5 bundle =="
    run_reakit bundle "$P/bundle.json" bundle \
      --out "$P/bundle.json" "$P/web.json" "$P/page.json" \
      --export-out "$P/exported.json" --overwrite

    echo "== 5/5 verify =="
    if run_reakit verify "$P/verify.json" verify --bundle "$P/bundle.json"; then
      echo "verify: ПРИНЯТ"
    else
      echo "verify: НЕ ПРИНЯТ (exit 4) — смотри $P/verify.json"
      exit 4
    fi
    echo "готово: $P/{targets,web,page,bundle,exported,verify}.json"
    ;;

  *)
    sed -n '2,16p' "${BASH_SOURCE[0]}"
    exit 1
    ;;
esac
