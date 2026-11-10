"""Мутационная проверка: ослабляем охранное условие и смотрим, падают ли тесты.

Тесты, которые «зеленеют» на ослабленном условии, ничего не доказывают.
Мутируется либо схема (`001_schema.sql`), либо шим `regexp` в `migrate.py` — то,
что тоже решает, примет ли БД значение. Каждая мутация откатывается: файл
восстанавливается из строки в памяти и сверяется побайтно.
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path("/home/deepseekclaw/projects/tg-board")
DB_DIR = ROOT / "server" / "db"
SCHEMA = DB_DIR / "001_schema.sql"
MIGRATE = DB_DIR / "migrate.py"

FILES = {
    "schema": SCHEMA,
    "migrate": MIGRATE,
}
ORIGINALS = {name: path.read_text(encoding="utf-8") for name, path in FILES.items()}

MUTATIONS = {
    "C1: глубина не проверяется": (
        "schema",
        "WHERE NEW.parent_id IN (SELECT id FROM categories)\n"
        "      AND EXISTS (SELECT 1 FROM categories WHERE parent_id IS NOT NULL);",
        "WHERE 0;",
    ),
    "P2: лимит 10 фото": (
        "schema",
        "WHERE (SELECT count(*) FROM listing_photos\n            WHERE listing_id = NEW.listing_id AND id <> NEW.id) >= 10;",
        "WHERE 0;",
    ),
    "E2: монотонность id": (
        "schema",
        "WHERE EXISTS (SELECT 1 FROM events WHERE id >= NEW.id);",
        "WHERE 0;",
    ),
    "L5: запрет недопустимого перехода": (
        "schema",
        "        OR (OLD.status = 'archived' AND NEW.status = 'pending')\n",
        "",
    ),
    "L5: простановка published_at": (
        "schema",
        "UPDATE listings SET published_at = NEW.updated_at",
        "UPDATE listings SET published_at = NULL",
    ),
    "L5: published_at не бэкдейтится": (
        "schema",
        "SET published_at = NEW.updated_at\n   WHERE id = NEW.id",
        "SET published_at = updated_at\n   WHERE id = NEW.id",
    ),
    # `CHECK` через `regexp` должен быть не мягче PostgreSQL `~`. Старый шим
    # пробовал оба порядка аргументов — и пропускал `slug = '[a-z]'`.
    "regexp: один порядок аргументов, как у `~`": (
        "migrate",
        "    def regexp(value, pattern) -> int:\n"
        "        if not isinstance(value, str) or not isinstance(pattern, str):\n"
        "            return 0\n"
        "        try:\n"
        "            return 1 if re.search(pattern, value) else 0\n"
        "        except re.error:",
        "    def regexp(value, pattern) -> int:\n"
        "        for v, pat in ((value, pattern), (pattern, value)):\n"
        "            if not isinstance(v, str) or not isinstance(pat, str):\n"
        "                continue\n"
        "            try:\n"
        "                if re.search(pat, v):\n"
        "                    return 1\n"
        "            except re.error:\n"
        "                continue\n"
        "        return 0\n"
        "        try:\n"
        "            return 1 if re.search(pattern, value) else 0\n"
        "        except re.error:",
    ),
}


def run_tests() -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(DB_DIR), "-p", "test_*.py"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    output = proc.stdout + proc.stderr
    failed = [line for line in output.splitlines() if line.startswith(("FAIL:", "ERROR:"))]
    if not failed and not proc.returncode == 0:
        # DDL не применился или другой сбой — не засчитываем как «поймано».
        failed = [line for line in output.splitlines() if line.startswith("dialect.") or "Error" in line][-1:]
    return proc.returncode == 0, "\n".join(failed) or "(нет падений)"


caught = 0
try:
    for name, (target, old, new) in MUTATIONS.items():
        path = FILES[target]
        original = ORIGINALS[target]
        if old not in original:
            print(f"{name}: МУТАЦИЯ НЕ ПРИМЕНИЛАСЬ (не найден фрагмент в {path.name})")
            continue
        mutated = original.replace(old, new, 1)
        print(f"{name} [{path.name}]: мутант = {(new.splitlines() or [old.splitlines()[0]])[0].strip()!r}")
        path.write_text(mutated, encoding="utf-8")
        try:
            ok, failed = run_tests()
        finally:
            path.write_text(original, encoding="utf-8")
        caught += not ok
        verdict = "НЕ ПОЙМАНА (плохо)" if ok else "поймана"
        print(f"   {verdict}")
        for line in failed.splitlines()[:4]:
            print("   ", line)
finally:
    for name, path in FILES.items():
        path.write_text(ORIGINALS[name], encoding="utf-8")
        print(f"{path.name} восстановлен:", path.read_text(encoding="utf-8") == ORIGINALS[name])
    print(f"итог: поймано {caught} из {len(MUTATIONS)}")
    sys.exit(0 if caught == len(MUTATIONS) else 1)
