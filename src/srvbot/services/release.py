"""Новые версии самого srvbot на GitHub. Здесь только проверка: ставит версию srvctl, после команды админа и PIN."""
import logging
import re
import time

import requests

from .. import VERSION
from ..config import REPO
from ..state import SET, STATE, save_state
from ..text import esc
from ..tg import kb, notify

log = logging.getLogger("srvbot")
EVERY = 12 * 3600    # как часто смотреть
RETRY = 3600         # GitHub не ответил
VERSION_RX = r"[0-9]{1,4}(\.[0-9]{1,4}){1,3}"
_next = 0.0


def newer(a, b=VERSION):
    """Сравниваем числа: 4.10 новее 4.9."""
    def key(v):
        n = [int(x) for x in v.split(".")]
        return n + [0] * (4 - len(n))
    return key(a) > key(b)


def latest():
    """Номер последнего релиза. Черновики и предварительные версии GitHub сюда не отдаёт."""
    r = requests.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=10,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "srvbot"})
    r.raise_for_status()
    tag = str(r.json().get("tag_name", "")).removeprefix("v")
    if not re.fullmatch(VERSION_RX, tag):
        raise ValueError("непонятный номер версии")
    return tag


def link(version):
    return f"https://github.com/{REPO}/releases/tag/v{version}"


def tick():
    """Зовут из фонового потока. Об одной версии сообщаем один раз."""
    global _next
    if not SET["n_ver"] or time.time() < _next:
        return
    _next = time.time() + RETRY
    try:
        v = latest()
    except (requests.RequestException, ValueError, AttributeError) as e:
        log.info("проверка новой версии: %s", type(e).__name__)
        return
    _next = time.time() + EVERY
    if newer(v) and v not in (STATE.get("release_told"), STATE.get("release_bad")):
        STATE["release_told"] = v
        save_state()
        notify(f"⬆️ <b>Вышла srvbot {esc(v)}</b>, сейчас стоит {VERSION}.\nЧто нового: {link(v)}\n\n"
               "Сам ничего не ставлю. Чтобы обновить, отправь /update", kb([[("⬆️ Обновить 🔒", f"self:go:{v}")]]))
