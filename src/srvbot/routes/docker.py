"""Docker: контейнеры, логи, очистка."""
from ..auth import confirm_kb
from ..router import action, ref, route
from ..shell import srvctl
from ..text import ANSI, esc, pre
from ..tg import BACK, kb, rk, send, show
from ..validators import BadInput, choice, integer

DSTATE = {"running": "🟢", "exited": "⚪", "paused": "🟡", "restarting": "🟡", "dead": "🔴", "created": "⚪"}
DACT_RU = {"start": "запустить", "stop": "остановить", "restart": "перезапустить", "rm": "удалить"}
CONTAINER = ref(("🐳 Docker", "dock"))
PAGE = 20   # Telegram: до 100 кнопок под сообщением
DOCK_BACK = [[("⬅️ Docker", "dock"), BACK]]


def dock_list():
    rc, out = srvctl("dps")
    if out.strip() == "__NODOCKER__":
        return None
    if rc != 0:
        raise BadInput("Docker установлен, но не отвечает: " + out[-500:])
    res = []
    for line in out.splitlines():
        f = line.split("\t")
        if len(f) >= 5:
            res.append({"id": f[0], "name": f[1], "image": f[2], "state": f[3], "status": f[4],
                        "ports": f[5] if len(f) > 5 else ""})
    return res


def dock_screen(msg, page=0):
    cs = dock_list()
    if cs is None:
        show(msg, "🐳 Docker не установлен.", kb([[BACK]]))
        return
    pages = max(1, (len(cs) + PAGE - 1) // PAGE)
    page = min(page, pages - 1)
    rows = [[(f"{DSTATE.get(c['state'], '⚪')} {c['name'][:30]}", f"dc:{rk(c['name'])}")] for c in cs[page * PAGE:(page + 1) * PAGE]]
    if pages > 1:
        rows.append([("◀️", f"dock:p:{max(0, page - 1)}"), (f"{page + 1}/{pages}", f"dock:p:{page}"),
                     ("▶️", f"dock:p:{min(pages - 1, page + 1)}")])
    rows += [[("📊 Нагрузка", "dock:stats"), ("💾 Место", "dock:df")],
             [("🧹 Удалить мусор 🔒", "dock:prune"), ("🔄", "dock"), BACK]]
    run_n = sum(1 for c in cs if c["state"] == "running")
    show(msg, f"🐳 <b>Docker</b>\nКонтейнеров: {len(cs)} · работают: {run_n}"
              + ("" if cs else "\n\nКонтейнеров пока нет."), kb(rows))


def dock_detail(msg, name):
    k = rk(name)
    rc, info = srvctl("dinfo", name)
    f = info.split("|")
    if rc != 0 or len(f) < 6:
        show(msg, "❌ " + esc(info), kb([[("⬅️ Docker", "dock")]]))
        return
    image, state, started, policy, restarts, ports = f[:6]
    st = ""
    if state == "running":
        _, s = srvctl("dstats", name, timeout=30)
        p = s.split("\t")
        if len(p) >= 6:
            st = f"\nCPU {esc(p[1])} · память {esc(p[2])} ({esc(p[3])})\nСеть {esc(p[4])} · диск {esc(p[5])}"
    text = (f"{DSTATE.get(state, '⚪')} <b>{esc(name)}</b>\nОбраз: <code>{esc(image)}</code>\n"
            f"Состояние: {esc(state)} с {esc(started[:19].replace('T', ' '))}\n"
            f"Автоперезапуск: {esc(policy or 'no')} · перезапусков {esc(restarts)}\n"
            f"Порты: {esc(ports.strip() or '—')}{st}")
    acts = [("⏹ Стоп 🔒", f"da:stop:{k}"), ("🔁 Рестарт 🔒", f"da:restart:{k}")] if state == "running" \
        else [("▶️ Старт 🔒", f"da:start:{k}"), ("🗑 Удалить 🔒", f"da:rm:{k}")]
    show(msg, text, kb([acts, [("📜 Логи 🔒", f"dl:{k}"), ("🔄", f"dc:{k}"), ("⬅️ Docker", "dock")]]))


@route("dock")
def docker(ctx):
    dock_screen(ctx.msg)


@route("dock:p", integer())
def docker_page(ctx, page):
    dock_screen(ctx.msg, page)


@route("dock:stats", slow=True)
def stats(ctx):
    _, out = srvctl("dstats", timeout=30)
    rows = [x.split("\t") for x in out.splitlines() if x.count("\t") >= 5]
    text = "\n".join(f"{esc(r[0])}: CPU {esc(r[1])} · RAM {esc(r[2])}" for r in rows) or esc(out) or "ничего не запущено"
    ctx.show("📊 <b>Нагрузка контейнеров</b>\n" + text, [[("🔄", ctx.data), ("⬅️ Docker", "dock")]])


@route("dock:df", slow=True)
def disk(ctx):
    ctx.show("💾 <b>Docker: место</b>\n" + pre(srvctl("ddf", timeout=60)[1]), DOCK_BACK)


@route("dock:prune", pin=True)
def ask_prune(ctx):
    ctx.show("🧹 Удалить остановленные контейнеры, неиспользуемые сети и образы без тегов?",
             confirm_kb(("dprune",), "dock"))


@route("dc", CONTAINER, slow=True)
def container(ctx, name):
    dock_detail(ctx.msg, name)


@route("dl", CONTAINER, pin=True, slow=True)   # в логах бывают пароли и личные данные
def container_log(ctx, name):
    _, out = srvctl("dlogs", name, timeout=30)
    send(ctx.cid, f"📜 <b>{esc(name)}</b>\n" + pre(ANSI.sub("", out) or "пусто"))


@route("da", choice(*DACT_RU), CONTAINER, pin=True)
def ask_action(ctx, act, name):
    ctx.show(f"Точно {DACT_RU[act]} контейнер <b>{esc(name)}</b>?", confirm_kb(("dact", act, name), f"dc:{rk(name)}"))


@action("dact", pin=True, slow=True)
def do_action(ctx, act, name):
    ctx.show(f"⏳ {DACT_RU[act].capitalize()} {esc(name)}…")
    rc, out = srvctl("dact", act, name, timeout=120)
    back = ("⬅️ Docker", "dock") if act == "rm" else ("⬅️ К контейнеру", f"dc:{rk(name)}")
    ctx.show(f"{'✅' if rc == 0 else '❌'} {esc(name)}: {esc(out[-500:])}", [[back, BACK]])


@action("dprune", pin=True, slow=True)
def do_prune(ctx):
    ctx.show("⏳ Удаляю мусор Docker…")
    rc, out = srvctl("dprune", timeout=600)
    ctx.show(f"{'✅' if rc == 0 else '❌'} " + pre(out or "готово"), DOCK_BACK)
