"""SSH-события из журнала systemd (хранятся в памяти)."""
import re
import threading
import time
from collections import Counter, deque
from datetime import datetime

from ..shell import run
from ..state import SET
from ..text import esc
from ..tg import notify

SSH_TAGS = ["-t", "sshd", "-t", "sshd-session"]
SSH_EV = deque(maxlen=20000)  # (ts, kind, user, ip); kind: ok | bad
_ssh_lock = threading.Lock()
RX_ACC = re.compile(r"Accepted (\S+) for (\S+) from (\S+) port")
RX_BAD_IP = (re.compile(r"from ([0-9a-fA-F:.]+) port"), re.compile(r"user (\S+) ([0-9a-fA-F:.]+) port"))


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
                SSH_EV.append((ts, "ok", user, ip))
            if notify_new and SET["n_ssh"]:
                notify(f"🔑 <b>Вход по SSH</b>\nПользователь: <code>{esc(user)}</code>\nIP: <code>{esc(ip)}</code>\n"
                       f"Способ: {esc(method)}\n🕒 {datetime.fromtimestamp(ts):%d.%m %H:%M:%S}")
            continue
        if any(k in msg for k in ("Failed", "Invalid user", "authenticating user", "invalid user")):
            mm = RX_BAD_IP[0].search(msg) or RX_BAD_IP[1].search(msg)
            if mm:
                with _ssh_lock:
                    SSH_EV.append((ts, "bad", "", mm.groups()[-1]))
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
        ev = [e for e in SSH_EV if e[0] >= since]
    ok = [e for e in ev if e[1] == "ok"]
    bad = Counter(e[3] for e in ev if e[1] == "bad")
    return ok, bad
