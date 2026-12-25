"""Сеть: трафик, соединения, порты."""
import re
from collections import Counter
from datetime import date, timedelta

import psutil

from ..router import route
from ..services.metrics import IFACE, M
from ..shell import srvctl
from ..state import STATE
from ..text import esc, human, rate
from ..tg import BACK

NET_BACK = [[("⬅️ Сеть", "net"), BACK]]


def traffic_line(days):
    t = STATE.get("traffic", {})
    keys = [(date.today() - timedelta(days=i)).isoformat() for i in range(days)]
    rx = sum(t.get(k, [0, 0])[0] for k in keys)
    tx = sum(t.get(k, [0, 0])[1] for k in keys)
    return f"⬇️ {human(rx)} ⬆️ {human(tx)}"


def net_text():
    c = psutil.net_io_counters(pernic=True).get(IFACE) if IFACE else psutil.net_io_counters()
    t = STATE.get("traffic", {})
    y = t.get((date.today() - timedelta(days=1)).isoformat(), [0, 0])
    lines = [f"🌐 <b>Сеть</b> · {esc(IFACE or 'все интерфейсы')}",
             f"Сейчас: ⬇️ {rate(M.rx)} · ⬆️ {rate(M.tx)}"]
    if c:
        lines.append(f"С загрузки: ⬇️ {human(c.bytes_recv)} · ⬆️ {human(c.bytes_sent)}")
    lines += ["", "<b>Трафик</b> (считается с запуска бота)",
              f"Сегодня: {traffic_line(1)}", f"Вчера: ⬇️ {human(y[0])} ⬆️ {human(y[1])}",
              f"7 дней: {traffic_line(7)}", f"30 дней: {traffic_line(30)}"]
    other = [(n, r) for n, r in M.nic_rates.items() if n != IFACE and (r[0] or r[1])]
    if other:
        lines.append("\n<b>Другие интерфейсы</b>")
        lines += [f"{esc(n)}: ⬇️ {rate(r[0])} ⬆️ {rate(r[1])}" for n, r in other[:6]]
    try:
        conns = psutil.net_connections(kind="inet")
        est = [x for x in conns if x.status == "ESTABLISHED" and x.raddr]
        listen = {(x.laddr.ip, x.laddr.port) for x in conns if x.status == "LISTEN"}
        ips = Counter(x.raddr.ip for x in est if not x.raddr.ip.startswith(("127.", "::1")))
        lines += ["", f"<b>Соединения</b>: установлено {len(est)}, слушающих портов {len(listen)}"]
        for ip, n in ips.most_common(6):
            lines.append(f"• <code>{esc(ip)}</code> — {n}")
    except (psutil.AccessDenied, OSError):
        pass
    return "\n".join(lines)


def conns_text():
    _, out = srvctl("conns")
    procs, ips = Counter(), Counter()
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        peer = f[4].rsplit(":", 1)[0].strip("[]")
        pm = re.search(r'\(\("([^"]+)"', line)
        procs[pm.group(1) if pm else "?"] += 1
        if not peer.startswith(("127.", "::1")):
            ips[peer] += 1
    lines = ["🔗 <b>Соединения по процессам</b>"]
    lines += [f"• {esc(p)} — {n}" for p, n in procs.most_common(10)] or ["нет"]
    lines += ["", "<b>Удалённые адреса</b>"] + [f"• <code>{esc(i)}</code> — {n}" for i, n in ips.most_common(10)]
    return "\n".join(lines)


def ports_text():
    _, out = srvctl("ports")
    lines = ["🔌 <b>Кто слушает порты</b>", "🌐 открыт наружу · 🔒 только локально", ""]
    seen = set()
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        proto, local = f[0], f[4]
        pm = re.search(r'\(\("([^"]+)"', line)
        proc = pm.group(1) if pm else "?"
        loc = local.startswith(("127.", "[::1]", "::1")) or "%lo" in local
        key = (proto, local.rsplit(":", 1)[-1], proc, loc)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"{'🔒' if loc else '🌐'} {esc(proto)} <code>{esc(local)}</code> — {esc(proc)}")
    return "\n".join(lines)


@route("net")
def network(ctx):
    ctx.show(net_text(), [[("🔗 Соединения", "conns"), ("🔌 Порты", "ports")],
                          [("🧰 Инструменты", "tools"), ("🧱 Фаервол", "fw")], [("🔄", "net"), BACK]])


@route("conns")
def connections(ctx):
    ctx.show(conns_text(), NET_BACK)


@route("ports")
def ports(ctx):
    ctx.show(ports_text(), NET_BACK)
