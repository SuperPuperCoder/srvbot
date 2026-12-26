"""Обновление самого srvbot: /update → новая версия с GitHub → PIN → установка с откатом при неудаче."""
import time

import requests

from .. import VERSION
from ..router import command, dispatch, route
from ..services import release
from ..shell import run, srvctl
from ..state import STATE, save_state
from ..text import ANSI, esc, pre
from ..tg import BACK, send
from ..validators import matches

UNIT = "srvbot-selfupdate"
WAIT = 20 * 60   # дольше установка не длится


@command("update")
def c_update(m):
    dispatch(send(m.chat.id, "⏳ Смотрю на GitHub…"), m.from_user.id, "self")


@route("self", slow=True)
def screen(ctx):
    try:
        v = release.latest()
    except (requests.RequestException, ValueError, AttributeError):
        ctx.show(f"❌ GitHub не ответил, попробуй позже. Сейчас стоит srvbot {VERSION}.", [[("🔄 Ещё раз", "self"), BACK]])
        return
    if not release.newer(v):
        ctx.show(f"✅ Стоит последняя версия srvbot: {VERSION}.\nПакеты Ubuntu обновляются отдельно: 🔄 Обновления.",
                 [[("🔄 Обновления", "upd"), BACK]])
        return
    ctx.show(f"⬆️ <b>srvbot {VERSION} → {esc(v)}</b>\nЧто нового: {release.link(v)}\n\n"
             "⚠️ Новый код получит root на этом сервере. Файлы сверю с контрольными суммами релиза. "
             "Если версия не запустится, вернусь на прежнюю.\nБот пропадёт примерно на минуту, остальные службы продолжат работать.",
             [[("⬆️ Обновить 🔒", f"self:go:{v}"), BACK]])


@route("self:go", matches(release.VERSION_RX), pin=True, slow=True)
def install(ctx, version):
    ctx.show(f"⏳ Скачиваю и проверяю srvbot {esc(version)}…")
    STATE["selfupdate"] = [version, time.time()]   # после перезапуска по этой записи скажем, чем кончилось
    save_state()
    rc, out = srvctl("selfupdate", version, timeout=300)
    if rc != 0:
        finish(ctx, "❌ Не обновил: " + esc(out[-500:]))
        return
    ctx.show(f"⏳ Ставлю srvbot {esc(version)}. Бот перезапустится и напишет, чем кончилось.")
    # новая версия перезапустит бота, и этот цикл оборвётся. Дошли до конца — значит, до перезапуска дело не дошло
    stop = time.time() + WAIT
    while time.time() < stop:
        time.sleep(5)
        if run(["systemctl", "is-active", UNIT])[1].strip() not in ("active", "activating"):
            time.sleep(5)
            break
    finish(ctx, f"❌ Обновление не поставилось, работает прежняя версия {VERSION}.\n"
                + pre(ANSI.sub("", srvctl("selfupdlog")[1]) or "лог пуст", 2500))


def finish(ctx, text):
    STATE.pop("selfupdate", None)
    save_state()
    ctx.show(text, [[("⬆️ Ещё раз", "self"), BACK]])


def started_note():
    """Строка для сообщения о запуске, если бот перезапустился из-за обновления. Запись не стираем: новая версия
    может упасть уже после этого сообщения, и тогда прежняя, вернувшись, должна сказать об откате."""
    job = STATE.get("selfupdate")
    if not (isinstance(job, list) and len(job) == 2 and isinstance(job[0], str) and isinstance(job[1], (int, float))):
        return ""
    if not 0 <= time.time() - job[1] < 2 * WAIT:
        return ""
    if job[0] == VERSION:
        return f"\n✅ Обновление до {VERSION} поставлено"
    return f"\n⚠️ Версия {esc(job[0])} не заработала, вернулась {VERSION}. Подробности: <code>srvctl selfupdlog</code> на сервере"
