#!/usr/bin/env python3
"""Сборка и проверка server/openapi.yaml (блок b2).

Пути лежат в двух фрагментах, схемы — в третьем; openapi.yaml собирается из них,
поэтому файл не разъезжается при ручных правках.

  python3 server/build_openapi.py           # собрать openapi.yaml
  python3 server/build_openapi.py --check   # только проверить существующий файл

Проверки: YAML парсится, все `$ref` разрешаются, у каждой операции есть operationId,
все ответы — объекты, нет дублей operationId.
"""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "openapi.yaml"
PARTS_PATHS = [ROOT / "openapi.part-paths.yaml", ROOT / "openapi.part-moderation.yaml"]
PARTS_COMPONENTS = ROOT / "openapi.part-components.yaml"
PARTS_SCHEMAS = ROOT / "openapi.part-schemas.yaml"
BANNER = "# СФАБРИКОВАНО: правьте openapi.part-*.yaml и запускайте server/build_openapi.py\n"


def assemble() -> str:
    head = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
    # шапка (info/servers/tags/security) хранится в openapi.head.yaml
    head_path = ROOT / "openapi.head.yaml"
    head = head_path.read_text(encoding="utf-8").rstrip("\n")
    parts = [head, "", "paths:"]
    for p in PARTS_PATHS:
        parts.append(p.read_text(encoding="utf-8").rstrip("\n"))
    parts.append("")
    parts.append(PARTS_COMPONENTS.read_text(encoding="utf-8").rstrip("\n"))
    parts.append(PARTS_SCHEMAS.read_text(encoding="utf-8").rstrip("\n"))
    return BANNER + "\n".join(parts) + "\n"


def collect_refs(node, acc):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                acc.add(v)
            else:
                collect_refs(v, acc)
    elif isinstance(node, list):
        for v in node:
            collect_refs(v, acc)


def resolve(doc, ref: str):
    assert ref.startswith("#/"), f"внешняя ссылка не поддерживается: {ref}"
    node = doc
    for part in ref[2:].split("/"):
        if part not in node:
            raise KeyError(ref)
        node = node[part]
    return node


def validate(path: Path) -> dict:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    errors = []

    if doc.get("openapi") != "3.1.0":
        errors.append(f"openapi: ожидается 3.1.0, получено {doc.get('openapi')}")

    refs = set()
    collect_refs(doc, refs)
    for ref in sorted(refs):
        try:
            resolve(doc, ref)
        except (KeyError, AssertionError) as e:
            errors.append(f"неразрешимый $ref: {ref} ({e})")

    seen_ops = {}
    for p, item in doc.get("paths", {}).items():
        if not p.startswith("/"):
            errors.append(f"путь без '/': {p}")
        for method, op in item.items():
            if method in ("parameters", "summary", "description"):
                continue
            if not isinstance(op, dict):
                errors.append(f"{p} {method}: операция не объект")
                continue
            op_id = op.get("operationId")
            if not op_id:
                errors.append(f"{p} {method}: нет operationId")
            elif op_id in seen_ops:
                errors.append(f"дубль operationId {op_id}: {seen_ops[op_id]} и {p} {method}")
            else:
                seen_ops[op_id] = f"{p} {method}"
            if not op.get("responses"):
                errors.append(f"{p} {method}: нет responses")
            if "tags" not in op:
                errors.append(f"{p} {method}: нет tags")

    tags = {t["name"] for t in doc.get("tags", [])}
    for p, item in doc.get("paths", {}).items():
        for method, op in item.items():
            if isinstance(op, dict):
                for t in op.get("tags", []):
                    if t not in tags:
                        errors.append(f"{p} {method}: тег {t} не объявлен в tags")

    # примеры: у каждого ответа 2xx с телом должен быть хотя бы один пример.
    # Схему примера проверяет server/check_examples.py (нужен jsonschema), здесь —
    # только наличие, чтобы новые ответы не появлялись без примера.
    for p, item in doc.get("paths", {}).items():
        for method, op in item.items():
            if not isinstance(op, dict) or "responses" not in op:
                continue
            for code, resp in op["responses"].items():
                if not str(code).startswith("2") or not isinstance(resp, dict):
                    continue
                for mt, media in (resp.get("content") or {}).items():
                    if not media.get("examples") and "example" not in media:
                        errors.append(f"{p} {method}: ответ {code} ({mt}) без примера")

    return {"errors": errors, "paths": len(doc.get("paths", {})),
            "operations": len(seen_ops), "refs": len(refs)}


def main():
    if "--check" not in sys.argv:
        OUT.write_text(assemble(), encoding="utf-8")
        print(f"собрано: {OUT}")
    res = validate(OUT)
    print(f"путей: {res['paths']}, операций: {res['operations']}, $ref: {res['refs']}")
    if res["errors"]:
        print("ОШИБКИ:")
        for e in res["errors"]:
            print("  -", e)
        sys.exit(1)
    print("OK: контракт валиден")


if __name__ == "__main__":
    main()
