"""Фоновый мониторинг: ресурсы, службы, итоги обновления, ежедневный отчёт, входы по SSH."""
import logging
import os
import threading
import time
from datetime import datetime

import psutil

from ..config import DISK_ALERT, MANAGED, MEM_ALERT, UPD_SUMMARY, WATCH
from ..state import SET, STATE, save_state
from ..text import esc, to_int
from ..tg import bot, kb, notify, rk, safe
from .caches import APT, AUDIT, reboot_needed, update_summary
from .metrics import M, disks
from .report import daily_report
from .ssh_log import ssh_backfill, ssh_follow
from .systemd import ICON, units_show

log = logging.getLogger("srvbot")


def flag(key, bad, good, bad_msg, good_msg):
    alerts = STATE.setdefault("alerts", {})
    on = alerts.get(key, False)
    if bad and not on:
        alerts[key] = True
        if SET["n_res"]:
            notify("⚠️ " + bad_msg)
    elif good and on:
        alerts[key] = False
        if SET["n_res"]:
            notify("✅ " + good_msg)


def check_resources():
    for mount, u in disks():
        dp, key, name = u.percent, "disk", "Диск"
        if mount != "/":
            key, name = f"disk:{mount}", f"Диск {esc(mount)}"
        flag(key, dp >= DISK_ALERT, dp < DISK_ALERT - 5, f"<b>{name} заполнен на {dp:.0f}%</b>", f"{name}: {dp:.0f}%")
    flag("mem", M.mem >= MEM_ALERT, M.mem < MEM_ALERT - 10, f"<b>Память занята на {M.mem:.0f}%</b>",
         f"Память: {M.mem:.0f}%")
    cpus = psutil.cpu_count() or 1
    l5 = os.getloadavg()[1]
    flag("load", l5 > cpus * 2, l5 < cpus, f"<b>Высокая нагрузка</b>: {l5:.2f} при {cpus} ядрах",
         f"Нагрузка снизилась: {l5:.2f}")


def check_units(prev):
    st = units_show(WATCH)
    for u in WATCH:
        i = st.get(u)
        if not i or i.get("LoadState") != "loaded":
            continue
        act, nr = i.get("ActiveState"), to_int(i.get("NRestarts"))
        p = prev.get(u)
        prev[u] = (act, nr)
        if p is None or not SET["n_svc"]:
            continue
        pact, pnr = p
        btn = [("📜 Лог", f"lg:{rk(u)}")]
        if u in MANAGED:
            btn.insert(0, ("🔁 Перезапустить", f"ask:svc:restart:{rk(u)}"))
        if pact == "active" and act in ("failed", "inactive"):
            notify(f"🔴 <b>{esc(u)}</b> остановилась ({esc(act)} / {esc(i.get('SubState', '?'))})", kb([btn]))
        elif pact in ("failed", "inactive") and act == "active":
            notify(f"🟢 <b>{esc(u)}</b> снова работает")
        elif nr > pnr:
            notify(f"🟡 <b>{esc(u)}</b> упала и перезапустилась сама (раз: {nr})", kb([btn]))


def check_update_done():
    try:
        mt = os.path.getmtime(UPD_SUMMARY)
    except OSError:
        return
    last = STATE.get("upd_mtime")
    if last is not None and mt <= last:
        return
    STATE["upd_mtime"] = mt
    save_state()
    if last is None:
        return
    threading.Thread(target=lambda: (APT.refresh(), AUDIT.refresh()), daemon=True).start()
    notify("🔄 <b>Обновление завершено</b>\n" + (update_summary() or ""),
           kb([[("🔁 Перезагрузить", "ask:reboot")]]) if reboot_needed() else None)


def check_daily():
    if not SET["report_on"]:
        return
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    due = now.strftime("%H:%M") >= SET["report_time"]
    if "report_day" not in STATE:
        STATE["report_day"] = today if due else ""
        save_state()
    elif due and STATE["report_day"] != today:
        STATE["report_day"] = today
        save_state()
        notify(daily_report())


def after_boot_check():
    st = units_show(MANAGED)
    down = [f"{ICON.get(i.get('ActiveState'), '⚪')} {u} — {i.get('ActiveState')}" for u, i in st.items()
            if i.get("LoadState") == "loaded" and i.get("ActiveState") != "active"]
    notify("⚠️ <b>После загрузки не работают:</b>\n" + esc("\n".join(down)) if down
           else "✅ Все службы поднялись после загрузки")


def monitor():
    prev = {}
    try:
        cursor = ssh_backfill()
    except Exception:  # noqa: BLE001
        log.exception("ssh backfill")
        cursor = None
    boot_pending = time.time() - psutil.boot_time() < 600
    started = time.time()
    while True:
        for fn in (lambda: check_units(prev), check_resources, check_update_done, check_daily):
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("мониторинг")
        try:
            cursor = ssh_follow(cursor)
        except Exception:  # noqa: BLE001
            log.exception("ssh follow")
        if boot_pending and time.time() - started > 90:
            boot_pending = False
            safe(after_boot_check)
        time.sleep(20)


def keepalive():
    """Раз в 40 с лёгкий запрос к Telegram: соединение в пуле остаётся открытым, и ответ на
    нажатие не ждёт нового TCP+TLS-рукопожатия."""
    while True:
        time.sleep(40)
        safe(bot.get_me)
