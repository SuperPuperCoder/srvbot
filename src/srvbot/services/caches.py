"""Кэши медленных данных: обновления apt и аудит безопасности."""
import logging
import os
import re
import threading
import time

from ..config import REBOOT_FLAG, UPD_SUMMARY
from ..shell import run, srvctl
from ..text import esc

log = logging.getLogger("srvbot")


class Cache:
    def __init__(self, fn, ttl):
        self.fn, self.ttl, self.val, self.ts = fn, ttl, None, 0.0
        self.lock = threading.Lock()

    def refresh(self):
        with self.lock:
            self.val, self.ts = self.fn(), time.time()
        return self.val

    def get(self, force=False):
        if force or self.val is None:
            return self.refresh()
        return self.val


def _apt():
    _, out = run(["apt", "list", "--upgradable"], 120)
    pk = [x for x in out.splitlines() if "/" in x and "upgradable" in x]
    return pk, [x for x in pk if "-security" in x]


def _audit():
    _, out = srvctl("audit", timeout=120)
    return [tuple(x.split("|", 1)) for x in out.splitlines() if "|" in x] or [("warn", "проверка не удалась: " + out[:200])]


APT = Cache(_apt, 1800)
AUDIT = Cache(_audit, 900)


def refresher():
    from . import release
    while True:
        try:
            release.tick()
        except Exception:  # noqa: BLE001
            log.exception("release")
        for c in (APT, AUDIT):
            if time.time() - c.ts > c.ttl:
                try:
                    c.refresh()
                except Exception:  # noqa: BLE001
                    log.exception("refresh")
        time.sleep(30)


def reboot_needed():
    return os.path.exists(REBOOT_FLAG)


def update_summary():
    try:
        with open(UPD_SUMMARY, encoding="utf-8", errors="replace") as f:
            raw = f.read()
    except OSError:
        return None
    out = []
    for line in raw.splitlines():
        line = re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", "", line).strip()
        if not line or "=====" in line:
            continue
        icon = "❌" if ("ОШИБКА" in line or "НЕ УДАЛСЯ" in line) else \
            "⚠️" if ("УЯЗВИМОСТЬ" in line or "ВНИМАНИЕ" in line) else "✅"
        out.append(f"{icon} {esc(line)}")
    return "\n".join(out)
