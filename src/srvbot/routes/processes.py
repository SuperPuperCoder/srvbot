"""Процессы: список, поиск, завершение."""
import re
from datetime import datetime

import psutil

from ..auth import confirm_kb
from ..mcp import hide_secrets
from ..router import action, command, route
from ..services.metrics import M
from ..shell import srvctl
from ..text import esc, human, pre
from ..tg import BACK, kb, send, show
from ..validators import choice, integer

PID = integer(1, 2 ** 22)


def proc_list(sort):
    # cpu_percent берём у sampler: свой замер потребовал бы паузы и сбил бы его интервал
    procs = [p.info for p in psutil.process_iter(["pid", "name", "username", "memory_info", "memory_percent"])]
    for p in procs:
        p["cpu_percent"] = M.proc_cpu.get(p["pid"], 0.0)
    key = (lambda x: x.get("cpu_percent") or 0) if sort == "cpu" else (lambda x: x.get("memory_percent") or 0)
    return sorted(procs, key=key, reverse=True), len(procs)


def ps_screen(msg, sort, query=None):
    procs, total = proc_list(sort)
    if query:
        q = query.lower()
        procs = [p for p in procs if q in (p.get("name") or "").lower()]
    top = procs[:15]
    rows = [f"{'PID':>7} {'CPU':>5} {'RAM':>6}  ИМЯ"]
    for p in top:
        rss = p["memory_info"].rss if p.get("memory_info") else 0
        rows.append(f"{p['pid']:>7} {p.get('cpu_percent') or 0:>4.0f}% {human(rss).replace(' ', ''):>6}  "
                    f"{(p.get('name') or '?')[:18]} ({(p.get('username') or '?')[:8]})")
    title = f"🔎 «{esc(query)}»: найдено {len(procs)}" if query else \
        f"⚙️ <b>Процессы</b> по {'CPU' if sort == 'cpu' else 'памяти'} · всего {total}"
    btn = [(f"{p['pid']} {(p.get('name') or '?')[:12]}", f"p:{p['pid']}") for p in top[:10]]
    grid = [btn[i:i + 2] for i in range(0, len(btn), 2)]
    other = "mem" if sort == "cpu" else "cpu"
    grid += [[(f"↕️ по {'памяти' if other == 'mem' else 'CPU'}", f"ps:{other}"), ("🔄", f"ps:{sort}"), BACK]]
    show(msg, title + "\n" + pre("\n".join(rows)) + "\nПоиск: <code>/ps имя</code>", kb(grid))


def proc_detail(pid):
    try:
        p = psutil.Process(pid)
        with p.oneshot():
            name, user, st = p.name(), p.username(), p.status()
            mem, mp = p.memory_info().rss, p.memory_percent()
            started = datetime.fromtimestamp(p.create_time()).strftime("%d.%m %H:%M:%S")
            thr, ppid = p.num_threads(), p.ppid()
            cmd = " ".join(p.cmdline()) or name
        cpu = M.proc_cpu.get(pid, 0.0)
        unit = ""
        try:
            with open(f"/proc/{pid}/cgroup") as f:
                mm = re.search(r"/([^/]+\.service)", f.read())
                unit = mm.group(1) if mm else ""
        except OSError:
            pass
        kids = len(p.children())
    except psutil.NoSuchProcess:
        return None
    except psutil.AccessDenied:
        return f"⚙️ PID {pid}: нет доступа к деталям"
    return (f"⚙️ <b>{esc(name)}</b> · PID {pid}\n"
            f"Пользователь: {esc(user)} · состояние: {esc(st)}\n"
            f"CPU: {cpu:.1f}% · RAM: {human(mem)} ({mp:.1f}%)\n"
            f"Потоков: {thr} · дочерних: {kids} · родитель: {ppid}\n"
            f"Запущен: {started}" + (f"\nСлужба: {esc(unit)}" if unit else "") +
            f"\n\n<b>Команда</b>\n<code>{esc(hide_secrets(cmd)[:700])}</code>")


@route("ps", choice("cpu", "mem"))
def processes(ctx, sort):
    ps_screen(ctx.msg, sort)


@route("p", PID)
def process(ctx, pid):
    text = proc_detail(pid)
    if text is None:
        ctx.show(f"Процесс {pid} уже завершился.", [[("⬅️ Процессы", "ps:cpu")]])
        return
    ctx.show(text, [[("⏹ Завершить 🔒", f"ask:kill:{pid}:TERM"), ("💀 Убить 🔒", f"ask:kill:{pid}:KILL")],
                    [("🔄", ctx.data), ("⬅️ Процессы", "ps:cpu")]])


@route("ask:kill", PID, choice("TERM", "KILL"), pin=True)
def ask_kill(ctx, pid, sig):
    text = proc_detail(pid) or f"PID {pid}"
    ctx.show(f"{'Завершить' if sig == 'TERM' else 'Принудительно убить'} процесс?\n\n{text}",
             confirm_kb(("kill", pid, sig), f"p:{pid}"))


@action("kill", pin=True)
def kill(ctx, pid, sig):
    rc, out = srvctl("kill", str(pid), sig)
    ctx.show(f"{'✅' if rc == 0 else '❌'} {esc(out)}", [[("⬅️ Процессы", "ps:cpu"), BACK]])


@command("ps")
def c_ps(m):
    q = (m.text or "").partition(" ")[2].strip()
    ps_screen(send(m.chat.id, "⚙️"), "cpu", q[:100] or None)
