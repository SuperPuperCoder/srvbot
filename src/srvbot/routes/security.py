"""Безопасность: аудит, fail2ban, входы по SSH."""
import ipaddress
from datetime import datetime

import psutil

from ..router import command, route
from ..services.caches import AUDIT
from ..services.ssh_log import ssh_stats
from ..services.ufw import f2b_parse
from ..shell import srvctl
from ..text import ago, esc, pre
from ..tg import BACK, kb, send

SEC_BACK = [[("⬅️ Безопасность", "sec"), BACK]]
SEC_ROWS = [[("🚫 fail2ban", "f2b"), ("🧱 ufw", "ufw"), ("🔌 Порты", "ports")],
            [("👣 Входы SSH", "ssh"), ("👥 Кто в системе", "who")],
            [("🔄 Перепроверить", "sec:fresh"), BACK]]


def audit_text(fresh=False):
    items = AUDIT.get(force=fresh)
    ok = sum(1 for lvl, _ in items if lvl == "ok")
    total = sum(1 for lvl, _ in items if lvl in ("ok", "warn"))
    lines = [f"🛡 <b>Безопасность: {ok} из {total}</b> · проверено {ago(AUDIT.ts)}", ""]
    order = {"warn": 0, "info": 1, "ok": 2}
    for lvl, txt in sorted(items, key=lambda x: order.get(x[0], 3)):
        lines.append({"ok": "✅", "warn": "⚠️"}.get(lvl, "ℹ️") + " " + esc(txt))
    return "\n".join(lines)


def ssh_text():
    ok, bad = ssh_stats()
    lines = ["👣 <b>SSH за 24 часа</b>", f"Успешных входов: {len(ok)}",
             f"Неудачных попыток: {sum(bad.values())} с {len(bad)} IP"]
    if ok:
        lines += ["", "<b>Последние входы</b>"]
        lines += [f"• {datetime.fromtimestamp(t):%d.%m %H:%M} — {esc(u)} с <code>{esc(ip)}</code>"
                  for t, _, u, ip in ok[-8:]]
    if bad:
        lines += ["", "<b>Кто ломится чаще всего</b>"] + [f"• <code>{esc(ip)}</code> — {n}" for ip, n in bad.most_common(8)]
    return "\n".join(lines)


def f2b_text():
    out, jails = f2b_parse()
    if not jails:
        return "🚫 fail2ban:\n" + pre(out)
    lines = ["🚫 <b>fail2ban</b>"]
    for name, cur, tot, ips in jails:
        lines.append(f"• <b>{esc(name)}</b>: забанено сейчас {cur}, всего {tot}")
        if ips:
            lines.append("  " + esc(", ".join(ips[:15])) + (" …" if len(ips) > 15 else ""))
    return "\n".join(lines) + "\n\nРазбанить: <code>/unban IP</code>"


def who_text():
    users = psutil.users()
    lines = ["👥 <b>Кто сейчас в системе</b>"]
    lines += [f"• {esc(u.name)} · {esc(u.terminal or '?')} · {esc(u.host or 'локально')} · с "
              f"{datetime.fromtimestamp(u.started):%d.%m %H:%M}" for u in users] or ["никого"]
    return "\n".join(lines)


@route("sec")
def security(ctx):
    ctx.show(audit_text(), SEC_ROWS)


@route("sec:fresh", slow=True)
def recheck(ctx):
    ctx.show("⏳ Проверяю…")
    ctx.show(audit_text(fresh=True), SEC_ROWS)


@route("f2b")
def fail2ban(ctx):
    ctx.show(f2b_text(), SEC_BACK)


@route("ufw")
def ufw_raw(ctx):
    ctx.show("🧱 <b>ufw</b>\n" + pre(srvctl("ufw")[1]), SEC_BACK)


@route("ssh")
def ssh_logins(ctx):
    ctx.show(ssh_text(), SEC_BACK)


@route("who")
def who(ctx):
    ctx.show(who_text(), SEC_BACK)


@command("security")
def c_security(m):
    send(m.chat.id, audit_text(), kb(SEC_ROWS))


@command("unban")
def c_unban(m):
    try:
        ip = str(ipaddress.ip_address((m.text or "").split()[1]))
    except (IndexError, ValueError):
        send(m.chat.id, "Использование: <code>/unban 1.2.3.4</code>")
        return
    rc, out = srvctl("unban", ip)
    if rc == 0 and out.strip() == "0":   # столько адресов разбанил fail2ban
        send(m.chat.id, f"ℹ️ {esc(ip)} и не был забанен в fail2ban. Запрет мог поставить фаервол: 🧱 Фаервол.")
        return
    send(m.chat.id, f"{'✅' if rc == 0 else '❌'} {esc(ip)}: {'разбанен' if rc == 0 else esc(out)}")
