"""Предупреждения о ресурсах."""
import time
from types import SimpleNamespace as NS

import psutil
import pytest

from srvbot import app, tg
from srvbot.services import metrics, monitor, ssh_log


@pytest.fixture
def mounts(monkeypatch):
    """Диски сервера: {точка монтирования: (устройство, тип, занято %)}."""
    table = {}

    def usage(path):
        if path not in table:
            raise OSError("нет такого диска")
        return NS(percent=table[path][2], total=100, used=table[path][2], free=100 - table[path][2])
    monkeypatch.setattr(psutil, "disk_partitions",
                        lambda all=False: [NS(mountpoint=m, device=d, fstype=t) for m, (d, t, _) in table.items()])
    monkeypatch.setattr(psutil, "disk_usage", usage)
    return table


def test_each_real_disk_is_listed_once(mounts):
    mounts.update({"/usr": ("/dev/vda1", "ext4", 10), "/": ("/dev/vda1", "ext4", 10), "/boot": ("/dev/vda2", "ext4", 20),
                   "/snap/core": ("/dev/loop0", "squashfs", 100)})
    assert [m for m, _ in metrics.disks()] == ["/", "/boot"]
    mounts.clear()
    mounts["/"] = ("overlay", "overlay", 5)   # контейнер: корень проверяем всегда
    assert [m for m, _ in metrics.disks()] == ["/"]


def test_no_false_good_news_after_start(mounts, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notify", sent.append)
    monkeypatch.setattr(monitor, "save_state", lambda: None)
    monkeypatch.setitem(monitor.STATE, "alerts", {"mem": True})
    monkeypatch.setattr(monitor.os, "getloadavg", lambda: (0, 0, 0), raising=False)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: NS(percent=95))
    monitor.check_resources()   # фоновые метрики ещё не собраны, а память по-прежнему занята
    assert sent == []


def test_one_ssh_attempt_is_counted_once(monkeypatch):
    monkeypatch.setattr(ssh_log, "SSH_BAD", {})
    ssh_log.SEEN.clear()
    now = time.time()
    ssh_log.parse_ssh("\n".join(f"{now} h sshd[1]: {x}" for x in (
        "Invalid user bob from 1.1.1.1 port 50", "Failed password for invalid user bob from 1.1.1.1 port 50 ssh2",
        "Connection closed by invalid user bob 1.1.1.1 port 50 [preauth]",
        "Connection closed by authenticating user root 2.2.2.2 port 60 [preauth]",
        "Failed password for root from 3.3.3.3 port 70 ssh2", "message repeated 2 times: [ Failed password for root from 3.3.3.3 port 70 ssh2]")))
    assert ssh_log.ssh_stats()[1] == {"1.1.1.1": 1, "2.2.2.2": 1, "3.3.3.3": 3}


def test_alert_for_every_disk(mounts, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notify", sent.append)
    monkeypatch.setitem(monitor.STATE, "alerts", {})
    monkeypatch.setitem(monitor.SET, "n_res", True)
    monkeypatch.setattr(monitor.os, "getloadavg", lambda: (0, 0, 0), raising=False)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: NS(percent=30))   # память машины, где идут тесты, ни при чём
    mounts.update({"/": ("/dev/vda1", "ext4", 10), "/data": ("/dev/vdb", "ext4", 95)})
    monitor.check_resources()
    monitor.check_resources()
    assert len(sent) == 1 and "/data" in sent[0] and "95%" in sent[0]
    mounts["/data"] = ("/dev/vdb", "ext4", 50)
    monitor.check_resources()
    assert len(sent) == 2 and sent[1].startswith("✅")


@pytest.fixture
def unit(monkeypatch):
    """Служба app: unit(состояние, перезапусков) → что бот написал об этом."""
    sent, prev = [], {}
    monkeypatch.setattr(monitor, "notify", lambda text, kb=None: sent.append(text))
    monkeypatch.setattr(monitor, "save_state", lambda: None)
    monkeypatch.setattr(monitor, "WATCH", ["app"])
    monkeypatch.setitem(monitor.STATE, "down", {})
    monkeypatch.setitem(monitor.SET, "n_svc", True)

    def check(state, restarts=0):
        monkeypatch.setattr(monitor, "units_show", lambda _: {
            "app": {"LoadState": "loaded", "ActiveState": state, "SubState": "x", "NRestarts": str(restarts)}})
        sent.clear()
        monitor.check_units(prev)
        return "".join(t[0] for t in sent)
    check.restart = prev.clear
    return check


def test_fall_after_failed_restarts_is_reported(unit):
    """active → activating → failed: раньше о последнем шаге бот молчал."""
    assert unit("active") == ""
    assert unit("activating", 3) == "🟡"
    assert unit("failed", 5) == "🔴"
    assert unit("failed", 5) == ""
    assert unit("activating") == "" and unit("active") == "🟢"


def test_fall_while_bot_was_restarting_is_reported(unit):
    unit("active")
    unit.restart()
    assert unit("inactive") == "🔴"
    unit.restart()
    assert unit("inactive") == ""   # второй раз о том же не пишем


def test_first_look_at_services(unit):
    assert unit("inactive") == ""   # выключенная служба — не авария
    monitor.STATE["down"].clear()
    assert unit("failed") == "🔴"


def test_boot_check_does_not_lie(monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notify", sent.append)
    monkeypatch.setattr(monitor, "save_state", lambda: None)
    monkeypatch.setattr(monitor, "MANAGED", ["app"])
    monkeypatch.setattr(monitor, "units_show", lambda _: {})
    monitor.after_boot_check()
    assert "не удалось узнать" in sent[0]


def test_unknown_service_is_reported_after_boot(monkeypatch):
    sent, state = [], {"down": {}}
    monkeypatch.setattr(monitor, "notify", sent.append)
    monkeypatch.setattr(monitor, "save_state", lambda: None)
    monkeypatch.setattr(monitor, "STATE", state)
    monkeypatch.setattr(monitor, "MANAGED", ["app", "net"])
    monkeypatch.setattr(monitor, "units_show", lambda _: {"app": {"LoadState": "loaded", "ActiveState": "active"}})
    monitor.after_boot_check()
    assert "net — служба не найдена" in sent[0] and state["down"] == {"app": False}


def test_bot_restart_is_not_a_server_boot(monkeypatch):
    sent, state = [], {}
    monkeypatch.setattr("srvbot.tg.notify", lambda text, *_: sent.append(text))
    monkeypatch.setattr("srvbot.state.STATE", state)
    monkeypatch.setattr("srvbot.state.save_state", lambda: None)
    monkeypatch.setattr(psutil, "boot_time", lambda: time.time() - 120)
    for boot in ("a", "a", "b"):
        monkeypatch.setattr("srvbot.state.boot_id", lambda b=boot: b)
        app.startup("")
    assert ["загрузился" in t for t in sent] == [True, False, True]


def test_first_update_is_reported(monkeypatch, tmp_path):
    sent, state = [], {}
    monkeypatch.setattr(monitor, "notify", lambda *a: sent.append(a))
    monkeypatch.setattr(monitor, "STATE", state)
    monkeypatch.setattr(monitor, "save_state", lambda: None)
    monkeypatch.setattr(monitor.threading, "Thread", lambda **k: NS(start=lambda: None))
    monkeypatch.setattr(monitor, "UPD_SUMMARY", str(tmp_path / "s"))
    monitor.check_update_done()
    (tmp_path / "s").write_text("итог", encoding="utf-8")
    monitor.check_update_done()
    monitor.check_update_done()
    assert len(sent) == 1


def test_undelivered_messages_are_sent_later(monkeypatch):
    sent, online = [], []

    def send(cid, text, markup=None):
        if not online:
            raise OSError("нет сети")
        sent.append(text)
    monkeypatch.setattr(tg, "send", send)
    tg._undelivered.clear()
    tg.notify("упала")
    tg.notify("поднялась")
    tg.resend_undelivered()
    assert sent == []
    online.append(1)
    tg.resend_undelivered()
    tg.resend_undelivered()
    assert sorted(sent) == ["поднялась", "упала"]


def test_bruteforce_does_not_hide_logins(monkeypatch):
    monkeypatch.setattr(ssh_log, "SSH_BAD", {})
    ssh_log.SSH_OK.clear()
    now = time.time()
    lines = [f"{now - 7200} Accepted publickey for root from 9.9.9.9 port 1 ssh2", f"{now - 90000} Failed password from 8.8.8.8 port 1"]
    lines += [f"{now - 60} Failed password for root from 10.{n % 3}.{n // 250 % 250}.{n % 250} port 1 ssh2" for n in range(30000)]
    ssh_log.parse_ssh("\n".join(lines))
    ok, bad = ssh_log.ssh_stats()
    assert [e[3] for e in ok] == ["9.9.9.9"] and sum(bad.values()) == 30000 and "8.8.8.8" not in bad
    assert len(bad) <= ssh_log.MAX_IPS + 1
