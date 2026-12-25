"""Статус и мониторинг."""
import os
import time

import psutil

from ..router import command, route
from ..services.metrics import HIST, IFACE, M
from ..services.report import daily_report, status_text
from ..text import esc, fmt_td, human, pbar, rate, spark
from ..tg import BACK, kb, send
from ..validators import choice


def monitor_text(hours):
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    l1, l5, l15 = os.getloadavg()
    lines = [f"📈 <b>Мониторинг</b> · аптайм {fmt_td(time.time() - psutil.boot_time())}", "",
             f"<b>CPU</b> {M.cpu:.0f}% · нагрузка {l1:.2f} / {l5:.2f} / {l15:.2f}"]
    for i, c in enumerate(M.percpu):
        lines.append(f"<code>ядро {i} {pbar(c)} {c:4.0f}%</code>")
    lines += [f"\n<b>Память</b>\n<code>RAM  {pbar(vm.percent)} {vm.percent:4.0f}%</code> {human(vm.used)} / {human(vm.total)}"]
    if sw.total:
        lines.append(f"<code>swap {pbar(sw.percent)} {sw.percent:4.0f}%</code> {human(sw.used)} / {human(sw.total)}")
    lines.append("\n<b>Диски</b>")
    seen = set()
    for p in psutil.disk_partitions(all=False):
        if p.fstype in ("squashfs", "tmpfs", "overlay") or p.device in seen:
            continue
        seen.add(p.device)
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        lines.append(f"<code>{esc(p.mountpoint[:10]):<10} {pbar(u.percent)} {u.percent:4.0f}%</code> "
                     f"{human(u.used)} / {human(u.total)}")
    lines.append(f"Диск I/O: чтение {human(M.dr)}/с · запись {human(M.dw)}/с")
    lines.append(f"\n<b>Сеть</b> ({esc(IFACE or 'все')}): ⬇️ {rate(M.rx)} ⬆️ {rate(M.tx)}")
    pts = [h for h in HIST if h[0] >= time.time() - hours * 3600]
    lab = "1 час" if hours == 1 else "24 часа"
    if pts:
        cpu, mem, rx, tx = ([p[i] for p in pts] for i in (1, 2, 3, 4))
        lines += [f"\n<b>Графики за {lab}</b>",
                  f"<code>CPU {spark(cpu, top=100)}</code> макс {max(cpu):.0f}%",
                  f"<code>RAM {spark(mem, top=100)}</code> макс {max(mem):.0f}%",
                  f"<code>⬇️  {spark(rx)}</code> макс {rate(max(rx))}",
                  f"<code>⬆️  {spark(tx)}</code> макс {rate(max(tx))}"]
    else:
        lines.append("\n<i>Графики появятся через минуту после запуска бота.</i>")
    users = psutil.users()
    if users:
        lines.append("\n👥 В системе: " + ", ".join(esc(f"{u.name}@{u.host or 'локально'}") for u in users))
    return "\n".join(lines)


@route("st")
def status(ctx):
    ctx.show(status_text(), [[("🔄 Обновить", "st"), BACK]])


@route("mon", choice("1", "24"))
def monitoring(ctx, hours):
    ctx.show(monitor_text(int(hours)), [[("1 час", "mon:1"), ("24 часа", "mon:24"), ("🔄", ctx.data)], [BACK]])


@command("status")
def c_status(m):
    send(m.chat.id, status_text(), kb([[("🔄 Обновить", "st"), BACK]]))


@command("report")
def c_report(m):
    send(m.chat.id, daily_report())
