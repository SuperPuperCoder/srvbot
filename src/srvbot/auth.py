"""Доступ: белый список админов, PIN-сессии, одноразовые подтверждения."""
import hashlib
import hmac
import logging
import re
import secrets
import time

from .config import ADMINS, PIN_HASH, SESSION_TTL
from .state import STATE, save_state
from .text import esc
from .tg import BACK, bot, kb, notify, safe, show

log = logging.getLogger("srvbot")

_denied = {}
SESS = {}
_pending = {}


def sess(uid):
    return SESS.setdefault(uid, {"until": 0, "mode": None, "pin_asked": 0, "cwd": "/root", "busy": False,
                                 "ai_busy": False, "ai_hist": []})


# Куда попадёт следующее сообщение. Режим всегда один, поэтому команда не уйдёт в ИИ, а вопрос — в терминал:
#   None                            никуда, бот покажет меню
#   ("term",) и ("ai",)             терминал и чат с ИИ
#   ("input", вид, данные, назад)   ответ на ask_input
#   ("pin", кнопка, режим)          PIN; потом «нажать» кнопку (пусто — ничего) и вернуться в режим
def mode(uid, kind=None):
    """Текущий режим; с kind — только если он этого вида."""
    m = sess(uid)["mode"]
    return m if m and kind in (None, m[0]) else None


def set_mode(uid, *new):
    sess(uid)["mode"] = new or None


def unlocked(uid):
    s = sess(uid)
    if s["until"] > time.time():
        s["until"] = time.time() + SESSION_TTL
        return True
    if s["mode"] == ("term",):
        s["mode"] = None
    return False


def lock(uid):
    set_mode(uid)
    sess(uid)["until"] = 0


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


PIN_TRIES, PIN_BLOCK = 3, 15 * 60


def pin_blocked(uid):
    """Сколько секунд ещё нельзя вводить PIN. Хранится на диске: перезапуск бота блокировку не снимает."""
    left = STATE["pin"].get(str(uid), [0, 0])[1] - time.time()
    return min(left, PIN_BLOCK) if left > 0 else 0   # часы могли перевести назад


def pin_failed(uid):
    """Считает неверный PIN → сколько попыток осталось (0 — вход заблокирован)."""
    fails = STATE["pin"].get(str(uid), [0, 0])[0] + 1
    STATE["pin"][str(uid)] = [0, time.time() + PIN_BLOCK] if fails >= PIN_TRIES else [fails, 0]
    save_state()
    return max(0, PIN_TRIES - fails)


def pin_accepted(uid):
    sess(uid)["until"] = time.time() + SESSION_TTL
    if STATE["pin"].pop(str(uid), None):
        save_state()


def like_pin(uid, text):
    """Похоже ли сообщение на PIN, отправленный мимо запроса. Сам PIN не сверяем: иначе его можно было бы подбирать."""
    if mode(uid, "input") or not re.fullmatch(r"\S{6,64}", text):
        return False
    if text.isdigit():
        return True
    # PIN из букв и цифр ждём только сразу после запроса. Обычные слова («спасибо») не трогаем
    return sess(uid)["until"] < time.time() < sess(uid)["pin_asked"] + 300 and not text.startswith("/") \
        and re.search(r"\d", text) is not None


def pin_ok(pin):
    try:
        algo, salt, h = PIN_HASH.split(":")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:  # noqa: BLE001
        return False


def require_unlock(msg, uid, then, back=None):
    """Доступ открыт? Если нет — спрашивает PIN, потом «нажимает» кнопку then и возвращает в режим back (или прежний)."""
    if unlocked(uid):
        return True
    if not PIN_HASH:
        show(msg, "🔒 PIN не настроен. Запусти <code>bash inst.sh</code> ещё раз — он предложит задать PIN.",
             kb([[BACK]]))
        return False
    if wait := pin_blocked(uid):
        show(msg, f"⛔ Слишком много неверных PIN. Попробуй через {int(wait // 60) + 1} мин.",
             kb([[BACK]]))
        return False
    before = back or mode(uid)
    set_mode(uid, "pin", then, before[2] if before and before[0] == "pin" else before)
    sess(uid)["pin_asked"] = time.time()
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
