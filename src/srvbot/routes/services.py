"""Службы systemd и их логи."""
from ..auth import confirm_kb, require_unlock
from ..config import MANAGED
from ..router import action, ref, route
from ..services.systemd import ICON, list_services, unit_detail, units_show
from ..shell import run, srvctl
from ..text import ANSI, esc, human, pre
from ..tg import BACK, kb, rk, send, show
from ..validators import BadInput, choice, integer

ACT_RU = {"start": "запустить", "stop": "остановить", "restart": "перезапустить"}
PAGE = 8
UNIT = ref(("🤖 Службы", "sv"))
ACT = choice(*ACT_RU)
OWN_LOGS = ["fail2ban", "srvbot", "ssh", "vps-autoupdate"]   # вместе со своими службами открываются без PIN


def svc_list_screen(msg, flt, page):
    allu = list_services()
    if flt == "run":
        items, title = [s for s in allu if s[3] == "running"], "▶️ Работающие службы"
    elif flt == "fail":
        items, title = [s for s in allu if s[2] == "failed"], "🔴 Упавшие службы"
    else:
        items, title = [s for s in allu if s[1] == "loaded"], "📋 Все службы"
    pages = max(1, (len(items) + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    chunk = items[page * PAGE:(page + 1) * PAGE]
    rows = [[(f"{ICON.get(s[2], '⚪')} {s[0][:30]}", f"su:{rk(s[0])}")] for s in chunk]
    nav = []
    if page > 0:
        nav.append(("◀️", f"svl:{flt}:{page - 1}"))
    nav.append((f"{page + 1}/{pages}", f"svl:{flt}:{page}"))
    if page < pages - 1:
        nav.append(("▶️", f"svl:{flt}:{page + 1}"))
    rows += [nav, [("⬅️ Службы", "sv"), BACK]]
    show(msg, f"<b>{title}</b>: {len(items)}" + ("" if items else "\nНичего нет 🎉"), kb(rows))


def unit_screen(msg, u):
    i = unit_detail(u)
    a = i.get("ActiveState", "?")
    mem = i.get("MemoryCurrent", "")
    mem = human(int(mem)) if mem.isdigit() else "—"
    cpu = i.get("CPUUsageNSec", "")
    cpu = f"{int(cpu) / 1e9:.0f} с" if cpu.isdigit() else "—"
    text = (f"{ICON.get(a, '⚪')} <b>{esc(u)}</b>\n{esc(i.get('Description', ''))}\n\n"
            f"Состояние: {esc(a)} ({esc(i.get('SubState', '?'))})\nАвтозапуск: {esc(i.get('UnitFileState') or '—')}\n"
            f"Запущена: {esc(i.get('ActiveEnterTimestamp') or '—')}\nPID: {esc(i.get('MainPID', '—'))} · "
            f"память {mem} · CPU {cpu}\nАвтоперезапусков: {esc(i.get('NRestarts', '0'))}\n"
            f"Пользователь: {esc(i.get('User') or 'root')}")
    k = rk(u)
    pfx = "ask:svc" if u in MANAGED else "ask:svca"
    lock = "" if u in MANAGED else " 🔒"
    rows = [[("▶️ Старт" + lock, f"{pfx}:start:{k}"), ("⏹ Стоп" + lock, f"{pfx}:stop:{k}"),
             ("🔁 Рестарт" + lock, f"{pfx}:restart:{k}")],
            [("📜 Лог" + ("" if u in OWN_LOGS else lock), f"lg:{k}"), ("🔄", f"su:{k}"), ("⬅️ Службы", "sv")]]
    if u == "srvbot":
        rows = rows[1:]
    show(msg, text, kb(rows))


@route("sv")
def services(ctx):
    allu = list_services()
    st = units_show(MANAGED)
    rows = [[(f"{ICON.get(st.get(u, {}).get('ActiveState'), '⚪')} {u}", f"su:{rk(u)}")]
            for u in MANAGED if st.get(u, {}).get("LoadState") == "loaded"]
    lost = [u for u in MANAGED if st.get(u, {}).get("LoadState") != "loaded"]
    rows += [[("▶️ Работающие", "svl:run:0"), ("🔴 Упавшие", "svl:fail:0"), ("📋 Все", "svl:all:0")],
             [("🐳 Docker", "dock"), ("🔄", "sv"), BACK]]
    ctx.show(f"🤖 <b>Службы</b>\nРаботают: {sum(1 for s in allu if s[3] == 'running')} · "
             f"упавших: {sum(1 for s in allu if s[2] == 'failed')} · всего {len(allu)}\n\n"
             f"⭐ Твои службы — управление без PIN, остальные 🔒 — после PIN."
             + (f"\n\n⚠️ Не найдены и не отслеживаются: <b>{esc(', '.join(lost))}</b>. Исправить имена: "
                "<code>bash inst.sh services</code> на сервере." if lost else "")
             + ("" if MANAGED else "\nВыбрать свои: <code>bash inst.sh services</code> на сервере."), rows)


@route("svl", choice("run", "fail", "all"), integer())
def service_list(ctx, flt, page):
    svc_list_screen(ctx.msg, flt, page)


@route("su", UNIT)
def service(ctx, unit):
    unit_screen(ctx.msg, unit)


@route("lg", UNIT)
def service_log(ctx, unit):
    # в журнале чужой программы могут быть пароли и личные данные
    if unit not in MANAGED + OWN_LOGS and not require_unlock(ctx.msg, ctx.uid, ctx.data):
        return
    name = unit_detail(unit).get("Id") or unit   # по второму имени (sshd) journalctl ничего не находит
    _, out = run(["journalctl", "-u", name, "-n", "50", "--no-pager", "-o", "short"], 30)
    send(ctx.cid, f"📜 <b>{esc(unit)}</b>\n" + pre(ANSI.sub("", out) or "пусто"))


@route("logs")
def logs(ctx):
    st = units_show(MANAGED + OWN_LOGS)
    names = list({i.get("Id", u): u for u, i in st.items() if i.get("LoadState") == "loaded"}.values())
    rows = [[(u, f"lg:{rk(u)}") for u in names[i:i + 2]] for i in range(0, len(names), 2)]
    ctx.show("📜 Логи какой службы показать?\nЛюбую другую — через 🤖 Службы → 📋 Все (после PIN).", rows + [[BACK]])


def ask_service(ctx, kind, act, unit):
    ctx.show(f"Точно {ACT_RU[act]} <b>{esc(unit)}</b>?", confirm_kb((kind, act, unit), f"su:{rk(unit)}"))


@route("ask:svc", ACT, UNIT)
def ask_managed(ctx, act, unit):
    if unit not in MANAGED:
        raise BadInput("Эта служба управляется только после PIN.", ("🤖 Службы", "sv"))
    ask_service(ctx, "svc", act, unit)


@route("ask:svca", ACT, UNIT, pin=True)
def ask_any(ctx, act, unit):
    ask_service(ctx, "svca", act, unit)


def do_service(ctx, sub, act, unit):
    ctx.show(f"⏳ {ACT_RU[act].capitalize()} {esc(unit)}…")
    rc, out = srvctl(sub, act, unit)
    units_show.clear()
    list_services.clear()
    last = out.splitlines()[-1] if out else ""
    ctx.show(f"{'✅' if rc == 0 else '❌'} <b>{esc(unit)}</b>: {esc(last)}", [[("⬅️ К службе", f"su:{rk(unit)}"), BACK]])


@action("svc", slow=True)
def do_managed(ctx, act, unit):
    do_service(ctx, "svc", act, unit)


@action("svca", pin=True, slow=True)
def do_any(ctx, act, unit):
    do_service(ctx, "svcany", act, unit)
