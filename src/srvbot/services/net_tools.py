"""Сетевые проверки с сервера: каждая функция получает текст и возвращает готовый HTML."""
import ipaddress
import os
import shutil
import socket
import ssl
import time
import urllib.request
from datetime import datetime, timezone

from ..shell import run
from ..text import esc, pre, rate
from ..validators import host_ok, host_port


def tool_ping(h):
    h = host_ok(h)
    rc, out = run(["ping", "-c", "4", "-W", "2", "-i", "0.5", h], 20)
    return f"📶 <b>ping {esc(h)}</b>\n" + pre(out)


def tool_trace(h):
    h = host_ok(h)
    if shutil.which("traceroute"):
        rc, out = run(["traceroute", "-n", "-w", "2", "-q", "1", "-m", "20", h], 60)
    elif shutil.which("tracepath"):
        rc, out = run(["tracepath", "-n", "-m", "20", h], 60)
    else:
        return "Нет traceroute/tracepath. Поставь: <code>apt install traceroute</code> (через терминал)."
    return f"🧭 <b>Маршрут до {esc(h)}</b>\n" + pre(out)


def tool_port(text):
    h, port = host_port(text)
    t = time.time()
    try:
        with socket.create_connection((h, port), timeout=5):
            return f"🔌 {esc(h)}:{port} — <b>открыт</b> ✅ ({(time.time() - t) * 1000:.0f} мс)"
    except socket.timeout:
        return f"🔌 {esc(h)}:{port} — <b>нет ответа</b> ⏱ (фильтруется или хост недоступен)"
    except OSError as e:
        return f"🔌 {esc(h)}:{port} — <b>закрыт</b> ❌ ({esc(e.strerror or str(e))})"


def tool_dns(h):
    h = host_ok(h)
    out = []
    try:
        ipaddress.ip_address(h)
        try:
            out.append("PTR: " + socket.gethostbyaddr(h)[0])
        except OSError:
            out.append("PTR: нет записи")
    except ValueError:
        if shutil.which("dig"):
            for t in ("A", "AAAA", "CNAME", "MX", "NS", "TXT"):
                _, r = run(["dig", "+short", "+time=3", "+tries=1", h, t], 15)
                if r:
                    out.append(f"{t}:\n  " + "\n  ".join(r.splitlines()[:8]))
        else:
            t0 = time.time()
            try:
                addrs = sorted({a[4][0] for a in socket.getaddrinfo(h, None)})
                out.append("Адреса:\n  " + "\n  ".join(addrs))
                out.append(f"Время ответа: {(time.time() - t0) * 1000:.0f} мс")
            except socket.gaierror as e:
                out.append(f"Не резолвится: {e}")
    return f"🔎 <b>DNS {esc(h)}</b>\n" + pre("\n".join(out) or "записей нет")


def tool_ssl(text):
    h, port = host_port(text, 443)
    ctx = ssl.create_default_context()
    note = ""
    try:
        with socket.create_connection((h, port), timeout=8) as s, ctx.wrap_socket(s, server_hostname=h) as ss:
            c = ss.getpeercert()
    except ssl.SSLCertVerificationError as e:
        return f"🔐 <b>{esc(h)}:{port}</b>\n❌ Сертификат не проходит проверку: {esc(e.verify_message or str(e))}"
    except OSError as e:
        return f"🔐 <b>{esc(h)}:{port}</b>\n❌ Не удалось подключиться: {esc(str(e))}"
    end = datetime.fromtimestamp(ssl.cert_time_to_seconds(c["notAfter"]), timezone.utc)
    days = (end - datetime.now(timezone.utc)).days
    issuer = dict(x[0] for x in c.get("issuer", ()))
    san = [v for k, v in c.get("subjectAltName", ()) if k == "DNS"]
    icon = "✅" if days > 14 else "⚠️" if days > 0 else "❌"
    if days <= 14:
        note = "\nСкоро истекает — проверь автопродление."
    return (f"🔐 <b>{esc(h)}:{port}</b>\n{icon} Действует до {end:%d.%m.%Y} — осталось {days} дн.\n"
            f"Выдал: {esc(issuer.get('organizationName', issuer.get('commonName', '?')))}\n"
            f"Домены: {esc(', '.join(san[:6]) or '—')}{note}")


def tool_myip():
    out = []
    for fam, url in (("IPv4", "https://api.ipify.org"), ("IPv6", "https://api64.ipify.org")):
        try:
            with urllib.request.urlopen(url, timeout=6) as r:
                ip = r.read(64).decode().strip()
                if fam == "IPv6" and ":" not in ip:
                    continue
                out.append(f"{fam}: <code>{esc(ip)}</code>")
        except OSError:
            pass
    return "🌍 <b>Внешний адрес сервера</b>\n" + ("\n".join(out) or "не удалось определить")


def tool_speed():
    base = "https://speed.cloudflare.com"
    hdr = {"User-Agent": "Mozilla/5.0"}
    lat = []
    for _ in range(3):
        t = time.time()
        with urllib.request.urlopen(urllib.request.Request(base + "/__down?bytes=0", headers=hdr), timeout=10):
            pass
        lat.append((time.time() - t) * 1000)
    size = 25_000_000
    t = time.time()
    got = 0
    with urllib.request.urlopen(urllib.request.Request(f"{base}/__down?bytes={size}", headers=hdr), timeout=60) as r:
        while True:
            b = r.read(65536)
            if not b:
                break
            got += len(b)
    down = got / (time.time() - t)
    data = os.urandom(10_000_000)
    t = time.time()
    with urllib.request.urlopen(urllib.request.Request(base + "/__up", data=data, headers=hdr, method="POST"),
                                timeout=60) as r:
        r.read()
    up = len(data) / (time.time() - t)
    return (f"⚡ <b>Скорость сервера</b> (Cloudflare)\n⬇️ Загрузка: <b>{rate(down)}</b>\n"
            f"⬆️ Отдача: <b>{rate(up)}</b>\n📶 Задержка: {min(lat):.0f} мс")


TOOL_FN = {"ping": tool_ping, "trace": tool_trace, "port": tool_port, "dns": tool_dns, "ssl": tool_ssl}
