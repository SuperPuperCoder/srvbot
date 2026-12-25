"""SSH-события из журнала systemd (хранятся в памяти)."""
import re
import threading
import time
from collections import Counter, OrderedDict, deque
from datetime import datetime

from ..shell import run
from ..state import SET
from ..text import esc
from ..tg import notify

SSH_TAGS = ["-t", "sshd", "-t", "sshd-session"]
# Входы и подбор паролей раздельно: тысячи неудачных попыток не вытеснят настоящие входы
SSH_OK = deque(maxlen=5000)   # (ts, "ok", user, ip)
SLOT = 600                    # неудачные попытки считаем по 10 минут: память не растёт с их числом
MAX_IPS = 2000                # разных адресов на отрезок, остальные — в общую строку
OTHER = "другие адреса"
SSH_BAD = {}                  # {номер отрезка: Counter(ip)}
_ssh_lock = threading.Lock()
RX_ACC = re.compile(r"Accepted (\S+) for (\S+) from (\S+) port")
RX_BAD = (re.compile(r"from ([0-9a-fA-F:.]+) port (\d+)"), re.compile(r"user \S+ ([0-9a-fA-F:.]+) port (\d+)"))
RX_REPEAT = re.compile(r"message repeated (\d+) times")
SEEN = OrderedDict()          # (ip, порт) → уже посчитанные попытки этого соединения


def _count_bad(msg, ip, port):
    """Одну попытку sshd описывает несколькими строками: «Invalid user», «Failed password», «Connection closed by…»."""
    seen = SEEN.pop((ip, port), None)
    if "Failed" in msg:
        repeat = RX_REPEAT.search(msg)
        n = int(repeat.group(1)) if repeat else 1
        SEEN[ip, port] = "failed"
        n -= seen == "invalid"   # эту попытку уже посчитали по «Invalid user»
    else:
        SEEN[ip, port] = seen or "invalid"
        n = 0 if seen else 1
    if len(SEEN) > 5000:
        SEEN.popitem(last=False)
    return n


def _add_bad(ts, ip, n):
    slot = int(ts // SLOT)
    with _ssh_lock:
        if slot not in SSH_BAD:
            SSH_BAD[slot] = Counter()
            for old in [s for s in SSH_BAD if s < slot - 24 * 3600 // SLOT]:
                del SSH_BAD[old]
        ips = SSH_BAD[slot]
        ips[ip if ip in ips or len(ips) < MAX_IPS else OTHER] += n


def parse_ssh(out, notify_new=False):
    cursor = None
    for line in out.splitlines():
        if line.startswith("-- cursor: "):
            cursor = line[11:].strip()
            continue
        parts = line.split(" ", 1)
        try:
            ts = float(parts[0])
        except (ValueError, IndexError):
            continue
        msg = parts[1] if len(parts) > 1 else ""
        m = RX_ACC.search(msg)
        if m:
            method, user, ip = m.groups()
            with _ssh_lock:
                SSH_OK.append((ts, "ok", user, ip))
            if notify_new and SET["n_ssh"]:
                notify(f"🔑 <b>Вход по SSH</b>\nПользователь: <code>{esc(user)}</code>\nIP: <code>{esc(ip)}</code>\n"
                       f"Способ: {esc(method)}\n🕒 {datetime.fromtimestamp(ts):%d.%m %H:%M:%S}")
            continue
        if any(k in msg for k in ("Failed", "Invalid user", "authenticating user", "invalid user")):
            mm = RX_BAD[0].search(msg) or RX_BAD[1].search(msg)
            n = _count_bad(msg, *mm.groups()) if mm else 0
            if n:
                _add_bad(ts, mm.group(1), n)
    return cursor


def ssh_backfill():
    _, out = run(["journalctl", *SSH_TAGS, "--since", "24 hours ago", "--no-pager", "-o", "short-unix",
                  "--show-cursor"], 120)
    cursor = parse_ssh(out)
    if not cursor:  # SSH-событий не было — берём позицию последней записи журнала вообще
        _, out = run(["journalctl", "-n", "1", "--no-pager", "-o", "cat", "--show-cursor"], 30)
        mm = re.search(r"^-- cursor: (\S+)", out, re.M)
        cursor = mm.group(1) if mm else None
    return cursor


def ssh_follow(cursor):
    args = ["journalctl", *SSH_TAGS, "--no-pager", "-o", "short-unix", "--show-cursor"]
    args += ["--after-cursor", cursor] if cursor else ["--since", "-1min"]
    _, out = run(args, 30)
    return parse_ssh(out, notify_new=bool(cursor)) or cursor


def ssh_stats(hours=24):
    since = time.time() - hours * 3600
    with _ssh_lock:
        ok = [e for e in SSH_OK if e[0] >= since]
        bad = Counter()
        for slot, ips in SSH_BAD.items():
            if slot > since // SLOT:
                bad.update(ips)
    return ok, bad
