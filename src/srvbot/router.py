"""Роутер: кнопки, команды, ввод текста и подтверждённые действия.

    @route("svl", choice("run", "all"), integer())   кнопка "svl:run:2"  → fn(ctx, "run", 2)
    @route("fv", ref(), pin=True)                    ключ из rk() → полное имя; сначала PIN
    @command("status")                               команда /status     → fn(message)
    @on_input("fw", pin=True)                        ответ на ask_input  → fn(message, text, данные)
    @action("reboot")                                после «✅ Да» из confirm_kb(("reboot",)) → fn(ctx)

Аргументы проверяются до вызова обработчика, поэтому внутри него они всегда корректны.
Любая ошибка обработчика ловится здесь: пользователь видит сообщение, бот работает дальше.
"""
import functools
import logging
import time
from typing import NamedTuple

from .auth import allowed, require_unlock, sess, take, unlocked
from .text import esc
from .tg import ANSWER_POOL, BACK, bot, error_text, kb, lookup, safe, send, show
from .validators import BadInput

log = logging.getLogger("srvbot")


class Ctx(NamedTuple):
    """Нажатие кнопки: сообщение с кнопкой, кто нажал, данные кнопки."""
    msg: object
    uid: int
    data: str

    @property
    def cid(self):
        return self.msg.chat.id

    def show(self, text, rows=None):
        return show(self.msg, text, kb(rows) if isinstance(rows, list) else rows)


class Route(NamedTuple):
    fn: object
    specs: tuple
    pin: bool
    pin_then: str


class Input(NamedTuple):
    fn: object
    pin: bool
    file: bool


class Action(NamedTuple):
    fn: object
    pin: bool


ROUTES, INPUTS, ACTIONS = {}, {}, {}


def _add(table, key, value):
    if key in table:
        raise RuntimeError(f"роут {key!r} объявлен дважды")
    table[key] = value


def route(key, *specs, pin=False, pin_then=""):
    """pin_then — какую кнопку «нажать» после ввода PIN (по умолчанию ту же самую)."""
    def wrap(fn):
        _add(ROUTES, key, Route(fn, specs, pin, pin_then))
        return fn
    return wrap


def on_input(kind, pin=False, file=False):
    """file=True — ждём документ, а не текст."""
    def wrap(fn):
        _add(INPUTS, kind, Input(fn, pin, file))
        return fn
    return wrap


def action(name, pin=False):
    def wrap(fn):
        _add(ACTIONS, name, Action(fn, pin))
        return fn
    return wrap


def ref(back=BACK):
    """Конвертер короткого ключа rk() в полное имя."""
    def conv(v):
        name = lookup(v)
        if name is None:
            raise BadInput("Список устарел, открой заново.", back)
        return name
    return conv


def resolve(data):
    """'svl:run:2' → (Route, ["run", 2]). Побеждает самый длинный подходящий ключ."""
    parts = data.split(":")
    for n in range(len(parts), 0, -1):
        r = ROUTES.get(":".join(parts[:n]))
        if r is None:
            continue
        # лишние двоеточия достаются последнему аргументу: "sch:t:04:30" → "04:30"
        rest = ":".join(parts[n:]).split(":", max(0, len(r.specs) - 1)) if n < len(parts) else []
        if len(rest) > len(r.specs):
            break
        args = [conv(v) for conv, v in zip(r.specs, rest)]
        for conv in r.specs[len(rest):]:
            if not hasattr(conv, "default"):
                raise BadInput("Кнопка повреждена.")
            args.append(conv.default)
        return r, args
    raise BadInput("Кнопка больше не поддерживается.")


def dispatch(msg, uid, data):
    ctx = Ctx(msg, uid, data)
    try:
        r, args = resolve(data)
    except BadInput as e:
        ctx.show("⌛ " + esc(str(e)), [[e.back or BACK]])
        return
    if r.pin and not require_unlock(msg, uid, r.pin_then or data):
        return
    try:
        r.fn(ctx, *args)
    except BadInput as e:
        ctx.show("❌ " + esc(str(e)), [[e.back or BACK]])


@route("do", str)
def confirmed(ctx, nonce):
    """Нажато «✅ Да»: одноразовый ключ → сохранённое действие."""
    a = take(nonce)
    if not a:
        ctx.show("⌛ Кнопка устарела. Повтори действие.", [[BACK]])
        return
    act = ACTIONS[a[0]]
    if act.pin and not unlocked(ctx.uid):
        ctx.show("🔒 Доступ истёк. Открой действие заново.", [[BACK]])
        return
    act.fn(ctx, *a[1:])


# ---- ожидание ввода
CANCEL_BACK = ("menu", "files", "fw", "tools", "dp", "ai")


def ask_input(ctx, kind, prompt, data=None, back="menu"):
    if kind not in INPUTS or back not in CANCEL_BACK:
        raise RuntimeError(f"ask_input: неизвестный ввод {kind!r} или возврат {back!r}")
    sess(ctx.uid)["await"] = (kind, data, back)
    ctx.show(prompt, [[("❌ Отмена", f"in:cancel:{back}")]])


@route("in:cancel", str)
def cancel_input(ctx, back):
    sess(ctx.uid)["await"] = None
    dispatch(ctx.msg, ctx.uid, back if back in CANCEL_BACK else "menu")


def feed_text(m, waiting):
    """Текст пришёл в ответ на ask_input."""
    kind, data, back = waiting
    uid, inp = m.from_user.id, INPUTS[kind]
    cancel = kb([[("❌ Отмена", f"in:cancel:{back}")]])
    if inp.file:
        send(m.chat.id, "📎 Жду файл (как документ). Или нажми «Отмена».", cancel)
        return
    sess(uid)["await"] = None
    if inp.pin and not unlocked(uid):
        require_unlock(send(m.chat.id, "🔒"), uid, "menu")
        return
    try:
        inp.fn(m, (m.text or "").strip(), data)
    except BadInput as e:
        sess(uid)["await"] = waiting
        send(m.chat.id, f"❌ {esc(str(e))}\nПопробуй ещё раз или нажми «Отмена».", cancel)


# ---- подключение к telebot
def guarded(fn):
    """Обработчик сообщения: только для админа, ошибки не выходят наружу."""
    @functools.wraps(fn)
    def inner(m):
        try:
            if allowed(m.from_user, m.chat):
                fn(m)
        except Exception as e:  # noqa: BLE001
            log.exception("сообщение: %s", fn.__name__)
            safe(send, m.chat.id, error_text(e))
    return inner


def command(*names):
    def wrap(fn):
        bot.message_handler(commands=list(names))(guarded(fn))
        return fn
    return wrap


@bot.callback_query_handler(func=lambda c: True)
def on_callback(c):
    ANSWER_POOL.submit(safe, bot.answer_callback_query, c.id)
    t0 = time.monotonic()
    try:
        if not c.message or not allowed(c.from_user, c.message.chat):
            return
        dispatch(c.message, c.from_user.id, c.data or "")
    except Exception as e:  # noqa: BLE001
        log.exception("кнопка %s", c.data)
        safe(send, c.message.chat.id, error_text(e))
    dt = time.monotonic() - t0
    if dt > 2:   # видно в journalctl -u srvbot: какие кнопки медленные
        log.warning("медленно: кнопка %s — %.1f с", (c.data or "")[:20], dt)
