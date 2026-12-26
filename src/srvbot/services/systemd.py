"""Состояние служб и таймера systemd."""
import re
import threading
import time

from ..shell import run
from ..state import SET

ICON = {"active": "🟢", "failed": "🔴", "inactive": "⚪", "activating": "🟡", "deactivating": "🟡",
        "reloading": "🟡"}


def ttl_cache(seconds):
    """Кэш результата на несколько секунд: экраны и мониторинг не дёргают systemctl повторно."""
    def wrap(fn):
        store, lock = {}, threading.Lock()

        def inner(*args):
            key = tuple(tuple(a) if isinstance(a, list) else a for a in args)
            now = time.time()
            with lock:
                hit = store.get(key)
            if hit and now - hit[0] < seconds:
                return hit[1]
            val = fn(*args)
            with lock:
                store[key] = (now, val)
            return val
        inner.clear = store.clear
        return inner
    return wrap


@ttl_cache(3)
def units_show(units):
    """→ {имя, как его спросили: свойства}. Имя бывает вторым: sshd — это ssh, и Id systemd вернёт уже настоящий."""
    if not units:
        return {}
    _, out = run(["systemctl", "show", "-p", "Id", "-p", "Names", "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
                  "-p", "NRestarts", *units])
    known, cur = {}, {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            for name in [cur.get("Id", ""), *cur.get("Names", "").split()]:
                known[name] = cur
            cur = {}
        elif "=" in line:
            k, v = line.split("=", 1)
            cur[k] = v
    found = {u: known.get(u + ".service") or known.get(u) for u in units}
    return {u: i for u, i in found.items() if i}


def unit_detail(u):
    _, out = run(["systemctl", "show", u, "-p", "Id", "-p", "Description", "-p", "LoadState", "-p", "ActiveState",
                  "-p", "SubState", "-p", "MainPID", "-p", "MemoryCurrent", "-p", "CPUUsageNSec",
                  "-p", "ActiveEnterTimestamp", "-p", "NRestarts", "-p", "UnitFileState", "-p", "User"])
    return dict(x.split("=", 1) for x in out.splitlines() if "=" in x)


@ttl_cache(5)
def list_services():
    _, out = run(["systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"])
    res = []
    for line in out.splitlines():
        p = line.split(None, 4)
        if len(p) >= 4 and p[0].endswith(".service"):
            res.append((p[0].removesuffix(".service"), p[1], p[2], p[3], p[4] if len(p) > 4 else ""))
    return res


@ttl_cache(30)
def timer_info():
    """→ (режим, время, следующий запуск). У выключенного таймера время старое, поэтому берём выбранное в боте."""
    _, out = run(["systemctl", "show", "vps-autoupdate.timer", "-p", "TimersCalendar", "-p",
                  "NextElapseUSecRealtime", "-p", "UnitFileState", "-p", "ActiveState"])
    d = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
    cal = re.search(r"OnCalendar=([^;}]+)", d.get("TimersCalendar", ""))
    cal = cal.group(1).strip() if cal else ""
    tm = re.search(r"(\d\d):(\d\d)", cal)
    mode = "off" if d.get("ActiveState") != "active" else ("weekly" if cal[:3].isalpha() else "daily")
    return mode, (f"{tm.group(1)}:{tm.group(2)}" if tm and mode != "off" else SET["upd_time"]), d.get("NextElapseUSecRealtime", "")
