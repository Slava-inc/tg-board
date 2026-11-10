#!/usr/bin/env python3
"""Разбор артефактов b1a: сырые JSON → факты для UX-SPEC.

Читает `evidence/b1a/{targets,web,page}.json` и печатает только то, что
**доказано** снимком: origin эталона, скрипты, эндпоинты, формы JSON-ответов,
ключи storage, наличие WebSocket. Всё, чего нет в файлах, оставляет пустым —
домысливать не должен (это и есть разница между `[выведено]` и фактом).

    python3 tools/parse-b1a.py                 # человекочитаемо
    python3 tools/parse-b1a.py --json          # машиночитаемо (для вставки в docs)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent.parent
DEFAULT_DIR = HERE / "evidence" / "b1a"


def load(path: Path) -> dict:
    """Читает JSON; отсутствующий файл — не ошибка, а «шаг не выполнен»."""
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"! {path.name}: не разобран ({exc})", file=sys.stderr)
        return {}


def dig(doc: dict, *keys, default=None):
    """Достаёт значение по пути, разворачивая evidence-обёртку rea."""
    for root in (doc, doc.get("normalized_result") or {}):
        cur = root
        for key in keys:
            if not isinstance(cur, dict) or key not in cur:
                cur = None
                break
            cur = cur[key]
        if cur is not None:
            return cur
    return default


def origin_of(url: str) -> str:
    parts = urlsplit(str(url))
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def from_targets(doc: dict) -> dict:
    targets = dig(doc, "targets", default=[]) or []
    pages = [
        {"id": t.get("id") or t.get("targetId"), "url": t.get("url", "")}
        for t in targets
        if isinstance(t, dict) and t.get("url")
    ]
    # Эталон — не клиент Telegram и не служебная страница (та же логика, что в capture-b1a.sh).
    noise = ("web.telegram.org", "chrome-error://", "about:blank", "devtools://", "chrome://")
    reference = [p for p in pages if not any(bad in p["url"] for bad in noise)]
    return {"pages": pages, "reference": reference,
            "origin": origin_of(reference[0]["url"]) if reference else ""}


def from_web(doc: dict) -> dict:
    routes = dig(doc, "routes", default=[]) or []
    endpoints = dig(doc, "endpoints", default=[]) or []
    ws = dig(doc, "observations", "websocket_shapes", default=[]) or []
    scripts = dig(doc, "capture", "scripts_observed",
                  default=dig(doc, "scripts_observed", default=0)) or 0
    return {
        "routes": [r if isinstance(r, str) else (r.get("url") or r.get("path") or str(r)) for r in routes],
        "endpoints": [e if isinstance(e, str) else (e.get("url") or str(e)) for e in endpoints],
        "websocket": [w.get("url", "") if isinstance(w, dict) else str(w) for w in ws],
        "scripts_observed": scripts,
    }


def from_page(doc: dict) -> dict:
    return {
        "json_shapes": dig(doc, "json_body_shapes",
                           default=dig(doc, "observations", "json_body_shapes", default=[])) or [],
        "storage_keys": dig(doc, "storage_keys",
                            default=dig(doc, "observations", "storage_keys", default=[])) or [],
        "accessibility_text": dig(doc, "accessibility_text",
                                  default=dig(doc, "observations", "accessibility_text", default="")) or "",
    }


def build(directory: Path) -> dict:
    t = from_targets(load(directory / "targets.json"))
    w = from_web(load(directory / "web.json"))
    p = from_page(load(directory / "page.json"))
    gaps = [name for name, path in (("targets", "targets.json"), ("web", "web.json"),
                                    ("page", "page.json"))
            if not (directory / path).is_file()]
    return {
        "origin": t["origin"],
        "pages": t["pages"],
        "routes": w["routes"],
        "endpoints": w["endpoints"],
        "websocket": w["websocket"],
        "scripts_observed": w["scripts_observed"],
        "json_shapes": p["json_shapes"],
        "storage_keys": p["storage_keys"],
        "accessibility_text": p["accessibility_text"],
        "missing_artifacts": gaps,
    }


def render(report: dict) -> str:
    out = [f"origin эталона: {report['origin'] or '— (не снят)'}"]
    scripts = report["scripts_observed"]
    out.append(f"скриптов в снимке: {scripts}"
               + ("" if scripts else "  ← 0 означает провал съёмки, а не «скриптов нет»"))
    out.append(f"страниц в CDP: {len(report['pages'])}")
    for page in report["pages"]:
        out.append(f"  · {page['url']}")
    out.append("")
    for title, key in (("маршруты", "routes"), ("эндпоинты", "endpoints"),
                       ("WebSocket", "websocket"), ("формы JSON-ответов", "json_shapes"),
                       ("ключи storage", "storage_keys")):
        items = report[key]
        out.append(f"{title}: {len(items)}")
        for item in items[:40]:
            out.append(f"  · {item}")
        if len(items) > 40:
            out.append(f"  … ещё {len(items) - 40}")
    if report["accessibility_text"]:
        text = " ".join(str(report["accessibility_text"]).split())
        out.append("")
        out.append(f"текст экрана (accessibility): {text[:600]}")
    if report["missing_artifacts"]:
        out.append("")
        out.append(f"не снято: {', '.join(report['missing_artifacts'])} — b1a не завершён")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Разбор артефактов b1a в факты для UX-SPEC")
    parser.add_argument("--dir", default=str(DEFAULT_DIR), help="каталог с targets/web/page.json")
    parser.add_argument("--json", action="store_true", help="вывести JSON вместо текста")
    args = parser.parse_args(argv)

    report = build(Path(args.dir))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
    # Ненулевой код, когда съёмки нет: это сигнал, а не успех.
    return 0 if not report["missing_artifacts"] else 6


if __name__ == "__main__":
    raise SystemExit(main())

