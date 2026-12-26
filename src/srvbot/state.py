"""Состояние между перезапусками. Битый state.json не мешает запуску: негодные поля отбрасываются."""
import json
import logging
import os
import re
import threading

import psutil

from .config import NOTIFY_SSH, REPORT_TIME, STATE_FILE

log = logging.getLogger("srvbot")
state_lock = threading.Lock()

DEFAULTS = {"report_time": REPORT_TIME, "report_on": True, "n_ssh": NOTIFY_SSH, "n_res": True, "n_svc": True, "n_ver": True,
            "upd_time": "04:30"}


def boot_id():
    """Одна и та же строка до перезагрузки сервера."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return str(round(psutil.boot_time() / 60))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def clean_state(raw):
    st = dict(raw) if isinstance(raw, dict) else {}
    old = st.get("settings") if isinstance(st.get("settings"), dict) else {}
    st["settings"] = {}
    for k, default in DEFAULTS.items():
        v = old.get(k, default)
        good = isinstance(v, bool) if isinstance(default, bool) else \
            isinstance(v, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", v)
        st["settings"][k] = v if good else default
    traffic = st.get("traffic") if isinstance(st.get("traffic"), dict) else {}
    st["traffic"] = {k: v for k, v in traffic.items()
                     if isinstance(v, list) and len(v) == 2 and all(_num(x) for x in v)}
    pins = st.get("pin") if isinstance(st.get("pin"), dict) else {}   # {id: [неверных PIN подряд, вход закрыт до]}
    st["pin"] = {k: v for k, v in pins.items() if isinstance(v, list) and len(v) == 2 and all(_num(x) for x in v)}
    down = st.get("down") if isinstance(st.get("down"), dict) else {}   # {служба: лежит ли}
    st["down"] = {k: v for k, v in down.items() if isinstance(v, bool)}
    if not isinstance(st.get("alerts"), dict):
        st["alerts"] = {}
    for k, good in (("upd_mtime", _num), ("report_day", lambda v: isinstance(v, str))):
        if k in st and not good(st[k]):
            del st[k]
    return st


def _load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return clean_state(json.load(f))
    except (OSError, ValueError):
        return clean_state({})


STATE = _load_state()
SET = STATE["settings"]


def save_state():
    """Диск может быть заполнен — бот при этом должен продолжать работать и предупредить."""
    with state_lock:
        try:
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(STATE, f)
            os.replace(tmp, STATE_FILE)
        except (OSError, RuntimeError, TypeError, ValueError) as e:
            log.warning("состояние не сохранено: %s", e)
