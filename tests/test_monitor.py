"""Предупреждения о ресурсах."""
from types import SimpleNamespace as NS

import psutil
import pytest

from srvbot.services import metrics, monitor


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


def test_alert_for_every_disk(mounts, monkeypatch):
    sent = []
    monkeypatch.setattr(monitor, "notify", sent.append)
    monkeypatch.setitem(monitor.STATE, "alerts", {})
    monkeypatch.setitem(monitor.SET, "n_res", True)
    monkeypatch.setattr(monitor.os, "getloadavg", lambda: (0, 0, 0), raising=False)
    mounts.update({"/": ("/dev/vda1", "ext4", 10), "/data": ("/dev/vdb", "ext4", 95)})
    monitor.check_resources()
    monitor.check_resources()
    assert len(sent) == 1 and "/data" in sent[0] and "95%" in sent[0]
    mounts["/data"] = ("/dev/vdb", "ext4", 50)
    monitor.check_resources()
    assert len(sent) == 2 and sent[1].startswith("✅")
