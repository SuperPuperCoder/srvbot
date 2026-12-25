"""Сводка о сервере и ежедневный отчёт."""
import os
import time
from datetime import date, datetime, timedelta

import psutil

from ..config import HOST, WATCH
from ..state import STATE
from ..text import esc, fmt_td, human, rate
from .caches import APT, AUDIT, reboot_needed
from .metrics import M
from .ssh_log import ssh_stats
from .systemd import ICON, list_services, timer_info, units_show
from .ufw import f2b_parse


def status_text():
    l1, l5, l15 = os.getloadavg()
    vm, sw, du = psutil.virtual_memory(), psutil.swap_memory(), psutil.disk_usage("/")
    lines = [f"📊 <b>{esc(HOST)}</b>",
             f"⏱ Аптайм: {fmt_td(time.time() - psutil.boot_time())}",
             f"⚙️ CPU: {M.cpu:.0f}% · нагрузка {l1:.2f} / {l5:.2f} / {l15:.2f} (ядер {psutil.cpu_count()})",
             f"🧠 RAM: {human(vm.used)} из {human(vm.total)} ({vm.percent:.0f}%)"
             + (f" · swap {sw.percent:.0f}%" if sw.total else ""),
             f"🗄 Диск: {human(du.used)} из {human(du.total)} ({du.percent:.0f}%)",
             f"🌐 Сеть: ⬇️ {rate(M.rx)} ⬆️ {rate(M.tx)}"]
    if reboot_needed():
        lines.append("⚠️ <b>Нужна перезагрузка</b> для применения обновлений")
    st = units_show(WATCH)
    lines += ["", "<b>Службы</b>"]
    for u in WATCH:
        i = st.get(u)
        if i and i.get("LoadState") == "loaded":
            a = i.get("ActiveState", "?")
            lines.append(f"{ICON.get(a, '⚪')} {esc(u)} — {esc(a)}")
    failed = [s for s in list_services() if s[2] == "failed"]
    if failed:
        lines.append(f"🔴 Упавших служб в системе: {len(failed)}")
    if APT.val is not None:
        pk, sec = APT.val
        lines += ["", f"🔄 Обновлений: {len(pk)} (безопасности: {len(sec)})"]
    mode, t, nxt = timer_info()
    lines.append(f"🗓 Автообновление: {'выкл' if mode == 'off' else esc(nxt)}")
    return "\n".join(lines)


def daily_report():
    parts = [f"📰 <b>Ежедневный отчёт</b> · {datetime.now():%d.%m.%Y}", "", status_text()]
    ok, bad = ssh_stats()
    parts += ["", f"👣 SSH за сутки: входов {len(ok)}, неудачных попыток {sum(bad.values())} с {len(bad)} IP"]
    parts += [f"  • {esc(u)} с <code>{esc(ip)}</code>" for _, _, u, ip in ok[-5:]]
    t = STATE.get("traffic", {}).get((date.today() - timedelta(days=1)).isoformat())
    if t:
        parts.append(f"🌐 Трафик за вчера: ⬇️ {human(t[0])} ⬆️ {human(t[1])}")
    _, jails = f2b_parse()
    if jails:
        parts.append("🚫 fail2ban: " + ", ".join(f"{esc(n)} — сейчас {c}, всего {tt}" for n, c, tt, _ in jails))
    items = AUDIT.refresh()
    ok_n = sum(1 for lvl, _ in items if lvl == "ok")
    parts.append(f"🛡 Безопасность: {ok_n} из {sum(1 for lvl, _ in items if lvl in ('ok', 'warn'))}")
    parts += [f"  ⚠️ {esc(x)}" for lvl, x in items if lvl == "warn"]
    return "\n".join(parts)
