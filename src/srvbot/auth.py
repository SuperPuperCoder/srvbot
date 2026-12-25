"""Доступ: белый список админов, PIN-сессии, одноразовые подтверждения."""
import hashlib
import hmac
import logging
import secrets
import time

from .config import ADMINS, PIN_HASH, SESSION_TTL
from .text import esc
from .tg import BACK, bot, kb, notify, safe, show

log = logging.getLogger("srvbot")

_denied = {}
SESS = {}
_pending = {}


def sess(uid):
    return SESS.setdefault(uid, {"until": 0, "term": False, "cwd": "/root", "await_pin": None,
                                 "busy": False, "fails": 0, "block": 0, "await": None,
                                 "ai": False, "ai_busy": False, "ai_hist": []})


def unlocked(uid):
    s = sess(uid)
    if s["until"] > time.time():
        s["until"] = time.time() + SESSION_TTL
        return True
    s["term"] = False
    return False


def lock(uid):
    s = sess(uid)
    s["term"], s["until"] = False, 0


def allowed(user, chat):
    if user and user.id in ADMINS and chat.type == "private":
        return True
    uid = user.id if user else 0
    log.warning("отказано: uid=%s chat=%s type=%s", uid, chat.id, chat.type)
    if chat.type != "private":
        safe(bot.leave_chat, chat.id)
    if time.time() - _denied.get(uid, 0) > 3600:
        _denied[uid] = time.time()
        who = esc(f"{(user.first_name or '') if user else ''} @{(user.username or '-') if user else '-'}")
        notify(f"⚠️ <b>Чужой пытался использовать бота</b>\nid <code>{uid}</code>, {who}, чат: {esc(chat.type)}")
    return False


def pin_ok(pin):
    try:
        algo, salt, h = PIN_HASH.split(":")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:  # noqa: BLE001
        return False


def require_unlock(msg, uid, then):
    if unlocked(uid):
        return True
    if not PIN_HASH:
        show(msg, "🔒 PIN не настроен. Запусти <code>bash inst.sh</code> ещё раз — он предложит задать PIN.",
             kb([[BACK]]))
        return False
    s = sess(uid)
    if s["block"] > time.time():
        show(msg, f"⛔ Слишком много неверных PIN. Попробуй через {int((s['block'] - time.time()) // 60) + 1} мин.",
             kb([[BACK]]))
        return False
    s["await_pin"] = then
    show(msg, "🔒 <b>Нужен PIN</b>\nОтправь PIN сообщением — я сразу его удалю.\n"
              "Доступ откроется на 15 минут (продлевается при действиях).", kb([[("❌ Отмена", "pin:cancel")]]))
    return False


def confirm_kb(action, back="menu"):
    now = time.time()
    for k in [k for k, (_, exp) in _pending.items() if exp < now]:
        _pending.pop(k, None)
    n = secrets.token_hex(6)
    _pending[n] = (action, now + 60)
    return kb([[("✅ Да", f"do:{n}"), ("❌ Отмена", back)]])


def take(n):
    item = _pending.pop(n, None)
    return item[0] if item and item[1] >= time.time() else None
