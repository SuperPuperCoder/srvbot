#!/usr/bin/env python3
"""Собирает bot.zip — архив, который понимает inst.sh.

    python scripts/build.py            → bot.zip в корне репозитория
    python scripts/build.py --out X    → в другое место

Одинаковый код всегда даёт одинаковый архив: даты фиксированы, переводы строк — LF.
"""
import argparse
import ast
import hashlib
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ("scripts/srvctl", "scripts/vps-autoupdate.sh")


def version():
    text = (ROOT / "src/srvbot/__init__.py").read_text(encoding="utf-8")
    return re.search(r'^VERSION = "(.+)"', text, re.M)[1]


def build(out):
    files = sorted((ROOT / "src/srvbot").rglob("*.py")) + [ROOT / s for s in SCRIPTS]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            data = p.read_bytes().replace(b"\r\n", b"\n")
            if p.suffix == ".py":
                ast.parse(data.decode("utf-8"), str(p))
            info = zipfile.ZipInfo(p.relative_to(ROOT).as_posix(), (2020, 1, 1, 0, 0, 0))
            info.external_attr = (0o644 if p.suffix == ".py" else 0o755) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out, len(files), hashlib.sha256(out.read_bytes()).hexdigest()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Сборка bot.zip")
    ap.add_argument("--out", default=ROOT / "bot.zip")
    path, n, digest = build(ap.parse_args().out)
    print(f"✔ {path} · версия {version()} · файлов {n}\n  sha256 {digest}")
