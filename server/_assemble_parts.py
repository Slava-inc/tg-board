#!/usr/bin/env python3
"""Одноразовая сборка фрагментов путей из /tmp/chunk_*.yaml (см. сборку b2).

Запускается из каталога проекта. После запуска фрагменты лежат в server/.
"""
import pathlib

ROOT = pathlib.Path("/home/deepseekclaw/projects/tg-board/server")
TMP = pathlib.Path("/tmp")


def chunk(n: str):
    f = next(TMP.glob(f"chunk_{n}_*.yaml"))
    return f.read_text(encoding="utf-8").rstrip("\n").split("\n")


def write(name: str, lines):
    (ROOT / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{name}: {len(lines)} строк, начало: {lines[0].strip()}")


# 1. contact: чанк 2 обрывает описание, чанк 3 — полный (начинается с parameters:)
c2, c3 = chunk("2"), chunk("3")
assert c2[-1].lstrip().startswith("ссылку `tg://`"), c2[-1][:40]
assert c3[1].strip() == "parameters:", c3[1]
c2 += [
    "        **только** текущему пользователю и не кэшируется (`Cache-Control: no-store`).",
    "        Вызов увеличивает `contactsCount` в статистике объявления (`E6-2`).",
]
contact = c2 + c3[1:]

# 2. my/listings: обрыв на schema: — дописываем ответ 401
c8 = chunk("8")
assert c8[-1].strip().startswith("schema:"), c8[-1][:40]
c8 += ["        '401':", "          $ref: '#/components/responses/Unauthorized'"]

# 3. stats: обрыв на '401': — дописываем rest
c10 = chunk("10")
assert c10[-1].strip() == "'401':", c10[-1]
c10 += [
    "          $ref: '#/components/responses/Unauthorized'",
    "        '403':",
    "          $ref: '#/components/responses/Forbidden'",
    "        '404':",
    "          $ref: '#/components/responses/NotFound'",
]

paths_a = (
    chunk("0") + [""] + chunk("1") + [""] + contact + [""]
    + chunk("4") + [""] + chunk("5") + [""] + chunk("6") + [""]
    + chunk("7") + [""] + c8 + [""] + chunk("9") + [""] + c10
)
write("openapi.part-paths.yaml", paths_a)
