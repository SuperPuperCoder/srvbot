"""Фоновые метрики: экраны берут готовые числа из памяти."""
import logging
import time
from collections import deque
from datetime import date

import psutil

from ..state import STATE, save_state, state_lock

log = logging.getLogger("srvbot")


class Metrics:
    cpu = 0.0
    percpu = []
    mem = 0.0
    rx = tx = 0.0
    dr = dw = 0.0
    nic_rates = {}
    proc_cpu = {}   # pid -> % CPU за последние 5 с (считает sampler, экран процессов не ждёт)


M = Metrics()
HIST = deque(maxlen=1440)  # раз в минуту: (ts, cpu, mem, rx, tx) — 24 часа


def sample_procs():
    M.proc_cpu = {p.pid: p.info["cpu_percent"] or 0.0 for p in psutil.process_iter(["cpu_percent"])}


def disks():
    """[(точка монтирования, использование)]: корень и остальные настоящие диски, каждый один раз."""
    found = {}
    for p in psutil.disk_partitions(all=False):
        # в песочнице systemd один диск смонтирован много раз (/usr, /etc) — берём самый короткий путь
        if p.fstype not in ("squashfs", "tmpfs", "overlay", "iso9660", "udf", "erofs") \
                and len(p.mountpoint) < len(found.get(p.device, p.mountpoint + " ")):
            found[p.device] = p.mountpoint
    out = []
    for m in sorted({"/", *found.values()}):
        try:
            u = psutil.disk_usage(m)
        except OSError:
            continue
        if u.total:
            out.append((m, u))
    return out


def main_iface():
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if p[1] == "00000000":
                    return p[0]
    except OSError:
        pass
    return None


IFACE = main_iface()


def traffic_add(rx, tx):
    with state_lock:
        t = STATE.setdefault("traffic", {})
        cur = t.setdefault(date.today().isoformat(), [0, 0])
        cur[0] += rx
        cur[1] += tx
        if len(t) > 35:
            for k in sorted(t)[:-35]:
                t.pop(k, None)


def sampler():
    psutil.cpu_percent(None)
    psutil.cpu_percent(None, percpu=True)
    sample_procs()
    last_net = psutil.net_io_counters(pernic=True)
    last_disk = psutil.disk_io_counters()
    last_t = time.time()
    acc, last_hist, last_save = [], time.time(), time.time()
    while True:
        time.sleep(5)
        try:
            now = time.time()
            dt = max(now - last_t, 0.1)
            last_t = now
            M.cpu = psutil.cpu_percent(None)
            M.percpu = psutil.cpu_percent(None, percpu=True)
            M.mem = psutil.virtual_memory().percent
            sample_procs()
            net = psutil.net_io_counters(pernic=True)
            rates, mrx, mtx = {}, 0, 0
            for nic, c in net.items():
                p = last_net.get(nic)
                if not p or nic == "lo":
                    continue
                drx, dtx = max(0, c.bytes_recv - p.bytes_recv), max(0, c.bytes_sent - p.bytes_sent)
                rates[nic] = (drx / dt, dtx / dt)
                if nic == IFACE or IFACE is None:
                    mrx += drx
                    mtx += dtx
            last_net = net
            M.nic_rates, M.rx, M.tx = rates, mrx / dt, mtx / dt
            traffic_add(mrx, mtx)
            d = psutil.disk_io_counters()
            if d and last_disk:
                M.dr = max(0, d.read_bytes - last_disk.read_bytes) / dt
                M.dw = max(0, d.write_bytes - last_disk.write_bytes) / dt
            last_disk = d
            acc.append((M.cpu, M.mem, M.rx, M.tx))
            if now - last_hist >= 60:
                HIST.append((now, *[sum(x) / len(x) for x in zip(*acc)]))
                acc, last_hist = [], now
            if now - last_save >= 300:
                save_state()
                last_save = now
        except Exception:  # noqa: BLE001
            log.exception("sampler")
