#!/usr/bin/env python3
"""Ищет в YAML-фрагментах plain-scalar'ы, содержащие «: » — это ломает парсер.

Печатает файл:строку и текст, чтобы поправить (обернуть в кавычки или блок |).
Запуск: python3 server/lint_yaml_scalars.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KEY = re.compile(r"^(\s*)(description|summary|title|detail|message):\s+(.*)$")

bad = 0
for f in sorted(ROOT.glob("openapi.part-*.yaml")) + [ROOT / "openapi.head.yaml"]:
    for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
        m = KEY.match(line)
        if not m:
            continue
        value = m.group(3)
        if value[:1] in ("|", ">", '"', "'", "{", "["):
            continue
        if re.search(r"[^ ]: [^ ]", value):
            bad += 1
            print(f"{f.name}:{n}: {line.strip()}")

print(f"проблемных строк: {bad}")
sys.exit(1 if bad else 0)
