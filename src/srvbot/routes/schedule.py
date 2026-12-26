"""Расписание автообновления, отчёта и уведомлений."""
from datetime import date, datetime

from ..router import route
from ..services.systemd import timer_info
from ..shell import srvctl
from ..state import SET, STATE, save_state
from ..text import esc
from ..tg import BACK, kb, send, show
from ..validators import TIME_RX, choice, matches

MODE_RU = {"daily": "каждый день", "weekly": "раз в неделю (вс)", "off": "выключено"}


def schedule_screen(msg):
    mode, t, nxt = timer_info()
    rt = SET["report_time"]
    mark = lambda cond: "✓ " if cond else ""  # noqa: E731
    onoff = lambda v: "вкл" if v else "выкл"  # noqa: E731
    text = (f"🗓 <b>Расписание</b>\nВремя сервера: {datetime.now():%H:%M} ({esc(datetime.now().astimezone().tzname() or '?')})\n\n<b>Автообновление</b>: {MODE_RU[mode]}"
            + (f" в {t}\nСледующий запуск: {esc(nxt)}" if mode != "off" else "") +
            f"\n\n<b>Ежедневный отчёт</b>: {('в ' + rt) if SET['report_on'] else 'выключен'}"
            f"\n\n<b>Уведомления</b>\n🔑 входы по SSH — {onoff(SET['n_ssh'])}\n"
            f"📈 диск / память / нагрузка — {onoff(SET['n_res'])}\n🤖 падения служб — {onoff(SET['n_svc'])}\n⬆️ новые версии бота — {onoff(SET['n_ver'])}")
    rows = [[(mark(mode == "daily") + "Каждый день", "sch:m:daily"), (mark(mode == "weekly") + "Раз в неделю", "sch:m:weekly"),
             (mark(mode == "off") + "Выкл", "sch:m:off")],
            [(mark(t == x) + x, f"sch:t:{x}") for x in ("02:00", "04:30", "06:00")],
            [(mark(SET["report_on"] and rt == x) + "📰 " + x, f"sch:r:{x}") for x in ("08:00", "09:00", "21:00")]
            + [(mark(not SET["report_on"]) + "без отчёта", "sch:r:off")],
            [(f"🔑 SSH: {onoff(SET['n_ssh'])}", "sch:n:n_ssh"), (f"📈 Ресурсы: {onoff(SET['n_res'])}", "sch:n:n_res"),
             (f"🤖 Службы: {onoff(SET['n_svc'])}", "sch:n:n_svc")],
            [(f"⬆️ Новые версии бота: {onoff(SET['n_ver'])}", "sch:n:n_ver")],
            [BACK]]
    show(msg, text, kb(rows))


@route("sch")
def schedule(ctx):
    schedule_screen(ctx.msg)


@route("sch:m", choice(*MODE_RU))
def set_mode(ctx, mode):
    ctx.show("⏳ Меняю расписание…")
    timer_info.clear()
    SET["upd_time"] = timer_info()[1]   # время, которое стоит на самом деле: его могли поменять на сервере
    save_state()
    apply_timer(ctx, mode)


@route("sch:t", matches(TIME_RX))
def set_time(ctx, at):
    SET["upd_time"] = at
    save_state()
    timer_info.clear()   # в кэше прежнее время
    mode = timer_info()[0]
    if mode == "off":
        schedule_screen(ctx.msg)
    else:
        apply_timer(ctx, mode)


def apply_timer(ctx, mode):
    rc, out = srvctl("schedule", mode, SET["upd_time"])
    timer_info.clear()
    if rc != 0:
        send(ctx.cid, "❌ " + esc(out))
    schedule_screen(ctx.msg)


@route("sch:r:off")
def report_off(ctx):
    SET["report_on"] = False
    save_state()
    schedule_screen(ctx.msg)


@route("sch:r", matches(TIME_RX))
def report_at(ctx, at):
    SET["report_on"], SET["report_time"] = True, at
    # время уже прошло — первый отчёт завтра, а не сразу
    STATE["report_day"] = date.today().isoformat() if datetime.now().strftime("%H:%M") >= at else ""
    save_state()
    schedule_screen(ctx.msg)


@route("sch:n", choice("n_ssh", "n_res", "n_svc", "n_ver"))
def toggle_notify(ctx, key):
    SET[key] = not SET[key]
    save_state()
    schedule_screen(ctx.msg)
