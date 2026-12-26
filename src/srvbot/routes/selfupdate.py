"""Обновление самого srvbot: /update → новая версия с GitHub → PIN → установка с откатом при неудаче."""
import time

import requests

from .. import VERSION
from ..router import command, dispatch, route
from ..services import release
from ..shell import run, srvctl
from ..state import STATE, save_state
from ..text import ANSI, esc, pre
from ..tg import BACK, notify, send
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
    again = f"❗ Версию {esc(v)} уже ставили, она не заработала. Лучше дождись следующей.\n\n" if STATE.get("release_bad") == v else ""
    ctx.show(f"⬆️ <b>srvbot {VERSION} → {esc(v)}</b>\nЧто нового: {release.link(v)}\n\n{again}"
             "⚠️ Новый код получит root на этом сервере. Файлы сверю с контрольными суммами релиза. "
             "Если версия не заработает, вернусь на прежнюю.\nБот пропадёт на несколько секунд, а итог напишет через минуту-две. "
             "Остальные службы продолжат работать.",
             [[("⬆️ Обновить 🔒", f"self:go:{v}"), BACK]])


@route("self:go", matches(release.VERSION_RX), pin=True, slow=True)
def install(ctx, version):
    ctx.show(f"⏳ Скачиваю и проверяю srvbot {esc(version)}…")
    STATE["selfupdate"] = [version, time.time()]   # после перезапуска по этой записи скажем, чем кончилось
    STATE["release_told"] = version                # админ о ней уже знает: чем бы ни кончилось, второй раз не зовём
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


def _target():
    """Версия, которую сейчас ставят, или None."""
    job = STATE.get("selfupdate")
    if isinstance(job, list) and len(job) == 2 and isinstance(job[0], str) and isinstance(job[1], (int, float)) \
            and 0 <= time.time() - job[1] < 2 * WAIT:
        return job[0]
    return None


def confirmed():
    """Бот проработал минуту и связался с Telegram — только теперь обновление удалось."""
    if _target() == VERSION:
        STATE.pop("selfupdate")
        save_state()
        notify(f"✅ Обновление до {VERSION} поставлено, бот работает")


def started_note():
    """Строка для сообщения о запуске, если бот перезапустился из-за обновления. Пока новая версия не подтвердилась,
    запись не стираем: если она упадёт, прежняя, вернувшись, должна сказать об откате."""
    v = _target()
    if v is None:
        return ""
    if v == VERSION:
        return "\n⏳ Проверяю новую версию, итог напишу через минуту"
    STATE.pop("selfupdate")   # сохранит startup
    STATE["release_bad"] = v
    return f"\n⚠️ Версия {esc(v)} не заработала, вернулась {VERSION}. Подробности: <code>srvctl selfupdlog</code> на сервере"
