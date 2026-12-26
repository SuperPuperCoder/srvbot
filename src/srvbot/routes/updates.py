"""Обновления Ubuntu и перезагрузка сервера."""
import os
import time
from datetime import datetime

from ..auth import confirm_kb
from ..config import UPD_SUMMARY
from ..router import action, route
from ..services.caches import APT, AUDIT, reboot_needed, update_summary
from ..services.systemd import timer_info
from ..shell import srvctl
from ..state import STATE, save_state
from ..text import ago, esc, pre
from ..tg import BACK, send, send_file


def updates_text():
    pk, sec = APT.get()
    lines = ["🔄 <b>Обновления</b>", f"Доступно пакетов: {len(pk)}, безопасности: {len(sec)} · проверено {ago(APT.ts)}"]
    lines += ["• " + esc(x.split("/")[0]) for x in sec[:15]]
    mode, t, nxt = timer_info()
    lines.append(f"\n🗓 Автообновление: {'выключено' if mode == 'off' else esc(nxt)}")
    if os.path.exists(UPD_SUMMARY):
        lines.append(f"📄 Последний запуск: {datetime.fromtimestamp(os.path.getmtime(UPD_SUMMARY)):%d.%m.%Y %H:%M}")
    if reboot_needed():
        lines.append("⚠️ <b>Нужна перезагрузка</b>")
    return "\n".join(lines)


@route("upd")
def updates(ctx):
    ctx.show(updates_text(), [[("▶️ Обновить сейчас", "ask:update"), ("🔍 Проверить", "upd:check")],
                              [("📄 Итог прошлого", "updlast"), ("🗓 Расписание", "sch")],
                              [("⬆️ Обновить самого бота", "self")], [BACK]])


@route("upd:check", slow=True)
def check(ctx):
    ctx.show("⏳ Обновляю список пакетов…")
    rc, out = srvctl("aptcheck", timeout=180)
    APT.refresh()
    AUDIT.refresh()
    if rc != 0:
        send(ctx.cid, "⚠️ Список пакетов скачать не удалось, показываю старый:\n" + pre(out or "нет ответа", 800))
    updates(ctx)


@route("updlast")
def last_summary(ctx):
    ctx.show("📄 <b>Последнее обновление</b>\n" + (update_summary() or "ещё не запускалось"),
             [[("📜 Полный лог", "updlog")], [("⬅️ Обновления", "upd"), BACK]])


@route("updlog")
def full_log(ctx):
    out = srvctl("updlog")[1]
    if len(out) > 3500:
        send_file(ctx.cid, out, "update-log.txt", "📜 Лог обновления")
    else:
        send(ctx.cid, "📜 <b>Лог обновления</b>\n" + pre(out or "пусто"))


@route("ask:update")
def ask_update(ctx):
    ctx.show("▶️ <b>Запустить обновление сейчас?</b>\nПатчи Ubuntu + библиотеки ботов. "
             "Боты с обновлёнными библиотеками перезапустятся.", confirm_kb(("update",), "upd"))


@action("update")
def do_update(ctx):
    rc, out = srvctl("update")
    ctx.show("▶️ Обновление запущено, пришлю итог (обычно 1–5 минут)." if rc == 0 else "❌ " + esc(out), [[BACK]])


@route("ask:reboot")
def ask_reboot(ctx):
    ctx.show("🔁 <b>Перезагрузить сервер?</b>\nСлужбы и боты будут недоступны 1–2 минуты, потом поднимутся сами. "
             "Я напишу, когда сервер вернётся.", confirm_kb(("reboot",)))


@action("reboot")
def do_reboot(ctx):
    STATE["reboot_requested"] = time.time()
    save_state()
    rc, out = srvctl("reboot")
    if rc != 0:
        STATE.pop("reboot_requested", None)
        save_state()
    ctx.show("🔁 Перезагрузка через 5 секунд. Напишу, когда вернусь." if rc == 0 else "❌ " + esc(out))
