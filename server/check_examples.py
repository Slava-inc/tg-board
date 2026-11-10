#!/usr/bin/env python3
"""Проверка примеров контракта по его же схемам (блок b2 / вход в b3).

Валидатор OpenAPI проверяет структуру документа, но не то, что примеры соответствуют
схемам. Здесь каждый `examples[*].value` из `server/openapi.yaml` проверяется
JSON Schema-валидатором, который берёт схемы прямо из `components.schemas`.

  /tmp/oasvenv/bin/python server/check_examples.py

Код выхода 1 — если хотя бы один пример не соответствует схеме.
"""
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

PATH = Path(__file__).resolve().parent / "openapi.yaml"


def iter_media_types(container, path):
    """Все content-объекты внутри ответов/тела запроса вместе с их путём."""
    if isinstance(container, dict):
        for key, value in container.items():
            if key == "content" and isinstance(value, dict):
                for media_type, media in value.items():
                    if isinstance(media, dict):
                        yield f"{path}/content/{media_type}", media
            yield from iter_media_types(value, f"{path}/{key}")
    elif isinstance(container, list):
        for i, value in enumerate(container):
            yield from iter_media_types(value, f"{path}/{i}")


def walk(doc):
    """Пары (путь примера, значение примера, схема для проверки)."""
    for path_name, item in doc.get("paths", {}).items():
        for method, op in item.items():
            if method in ("parameters", "summary", "description"):
                continue
            containers = [("responses", op.get("responses") or {})]
            if "requestBody" in op:
                containers.append(("requestBody", op["requestBody"]))
            for label, container in containers:
                base = f"paths/{path_name}/{method}/{label}"
                for media_path, media in iter_media_types(container, base):
                    schema = media.get("schema")
                    if not schema:
                        continue
                    for name, ex in (media.get("examples") or {}).items():
                        if isinstance(ex, dict) and isinstance(ex.get("$ref"), str):
                            ref = ex["$ref"]
                            if ref.startswith("#/components/examples/"):
                                key = ref.split("/")[-1]
                                target = (doc.get("components", {}).get("examples") or {}).get(key)
                                if target is None:
                                    raise SystemExit(f"нет components.examples/{key} (из {media_path})")
                                yield f"{media_path}/examples/{name}(${key})", target.get("value"), schema
                            continue
                        if isinstance(ex, dict) and "value" in ex:
                            yield f"{media_path}/examples/{name}", ex["value"], schema
                    if "example" in media:
                        yield f"{media_path}/example", media["example"], schema


def main():
    doc = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    schemas = doc["components"]["schemas"]
    checked = failed = 0
    for where, example, schema in walk(doc):
        ref = schema.get("$ref")
        if ref and ref.startswith("#/components/schemas/"):
            name = ref.split("/")[-1]
        elif "$ref" in schema and not ref.startswith("#/components/schemas/"):
            print(f"пропуск {where}: $ref вне components.schemas ({ref})")
            continue
        else:
            name = None  # инлайн-схема проверяется как есть
        registry = Registry().with_resource(
            "", Resource(contents=doc, specification=DRAFT202012)
        )
        validator = Draft202012Validator(
            doc, registry=registry
        ).evolve(schema=schema)
        errors = sorted(validator.iter_errors(example), key=lambda e: list(e.path))
        checked += 1
        label = name or "<inline>"
        if errors:
            failed += 1
            print(f"НЕ СООТВЕТСТВУЕТ {where} → {label}")
            for e in errors:
                print(f"   - /{'/'.join(map(str, e.path))}: {e.message}")
        else:
            print(f"ok  {where} → {label}")
    print(f"\nпроверено примеров: {checked}, ошибок: {failed}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
