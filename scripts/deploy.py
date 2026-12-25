#!/usr/bin/env python3
"""Автодеплой на свой сервер: тесты → сборка → копирование по SSH → bash inst.sh update.

    python scripts/deploy.py              выложить
    python scripts/deploy.py --dry-run    проверить и показать команды, на сервер не заходить
    python scripts/deploy.py --force      переустановить, даже если версия та же

Адрес сервера — в файле deploy.env в корне репозитория (он в .gitignore):
    DEPLOY_HOST=root@203.0.113.10
    DEPLOY_PORT=22
    DEPLOY_KEY=C:/Users/me/.ssh/id_ed25519
    DEPLOY_DIR=/root/srvbot-deploy
Обязателен только DEPLOY_HOST. Если новая версия не запустится, inst.sh сам вернёт прежнюю.
"""
import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from build import ROOT, build, version

CONFIG = ROOT / "deploy.env"


def load_config(text, env=None):
    conf = {"DEPLOY_HOST": "", "DEPLOY_PORT": "22", "DEPLOY_KEY": "", "DEPLOY_DIR": "/root/srvbot-deploy"}
    for line in text.splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and key.strip() in conf:
            conf[key.strip()] = value.strip().strip("\"'")
    conf.update({k: v for k, v in (env or {}).items() if k in conf and v})
    rules = {"DEPLOY_HOST": r"([a-z_][a-z0-9_-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*", "DEPLOY_PORT": r"[0-9]{1,5}",
             "DEPLOY_DIR": r"/[A-Za-z0-9._/-]+"}
    for key, rx in rules.items():
        if not re.fullmatch(rx, conf[key]):
            raise SystemExit(f"✖ {key}: пусто или недопустимое значение (см. python scripts/deploy.py --help)")
    if ".." in conf["DEPLOY_DIR"]:
        raise SystemExit("✖ DEPLOY_DIR: нельзя использовать ..")
    if conf["DEPLOY_KEY"] and not Path(conf["DEPLOY_KEY"]).expanduser().is_file():
        raise SystemExit("✖ DEPLOY_KEY: такого файла нет")
    return conf


def commands(conf, zip_path, force=False):
    host, folder = conf["DEPLOY_HOST"], conf["DEPLOY_DIR"]
    key = ["-i", str(Path(conf["DEPLOY_KEY"]).expanduser())] if conf["DEPLOY_KEY"] else []
    root = "" if host.startswith("root@") else "sudo "
    d = shlex.quote(folder)
    return [
        ["ssh", *key, "-p", conf["DEPLOY_PORT"], host, f"mkdir -p {d} && chmod 700 {d}"],
        ["scp", *key, "-P", conf["DEPLOY_PORT"], str(zip_path), str(ROOT / "inst.sh"), f"{host}:{folder}/"],
        ["ssh", *key, "-t", "-p", conf["DEPLOY_PORT"], host,
         f"cd {d} && {root}bash inst.sh update{' --force' if force else ''}"],
    ]


def step(text):
    print(f"\n==> {text}", flush=True)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="не заходить на сервер")
    ap.add_argument("--force", action="store_true", help="переустановить ту же версию")
    args = ap.parse_args()
    conf = load_config(CONFIG.read_text(encoding="utf-8") if CONFIG.is_file() else "", os.environ)

    step("Тесты")
    if subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT).returncode:
        raise SystemExit("✖ тесты не прошли — на сервер ничего не отправлено")
    with tempfile.TemporaryDirectory() as tmp:
        step(f"Сборка версии {version()}")
        zip_path, n, digest = build(Path(tmp) / "bot.zip")
        print(f"файлов {n}, sha256 {digest}")
        for cmd in commands(conf, zip_path, args.force):
            step(" ".join(cmd))
            if not args.dry_run and subprocess.run(cmd).returncode:
                raise SystemExit("✖ команда завершилась с ошибкой — смотри вывод выше")
    print("\n✔ " + ("проверка пройдена, на сервер ничего не отправлено" if args.dry_run else "готово"))


if __name__ == "__main__":
    main()
