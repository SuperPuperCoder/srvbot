"""Терминал root (после PIN)."""
import logging
import os
import re
import threading
import time

from ..auth import confirm_kb, lock, require_unlock, sess, unlocked
from ..config import EXEC_TIMEOUT
from ..router import action, command, route
from ..shell import srvctl
from ..text import ANSI, esc, pre
from ..tg import BACK, error_text, kb, safe, send, send_file, show
from ..validators import command_ok
from .menu import main_kb

log = logging.getLogger("srvbot")

DANGER = re.compile(
    r"\brm\s+(-\S*\s+)*-\S*[rf]\S*\s+(/|/\*|~|/root|/etc|/usr|/var|/boot|/home)(\s|$)|\bmkfs|\bdd\b.*\bof=/dev/"
    r"|:\(\)\s*\{|(?:^|[;&|(]\s*|\bsudo\s+)(shutdown|poweroff|halt|reboot|userdel|passwd|init\s+[06])(?![\w.-])"
    r"|>\s*/dev/[sv]d"
    r"|\bufw\s+(disable|reset)|\biptables\s+-F|\bsystemctl\s+(stop|disable|mask)\s+(ssh|sshd|srvbot)\b"
    r"|\bch(mod|own)\s+-R\s+\S+\s+/(\s|$)|\bwipefs|\bfdisk|\bparted", re.I)
INTERACTIVE = {"nano", "vim", "vi", "htop", "less", "more", "watch", "man", "mc", "ssh", "top", "screen", "tmux", "su"}


def term_kb():
    return kb([[("df -h", "tq:df -h"), ("free -h", "tq:free -h"), ("uptime", "tq:uptime")],
               [("top", "tq:top -bn1 | head -25"), ("docker ps", "tq:docker ps"), ("ip a", "tq:ip -br a")],
               [("🔒 Выйти и закрыть", "term:off"), BACK]])


def term_on(msg, uid):
    s = sess(uid)
    s["term"] = True
    show(msg, f"💻 <b>Терминал</b> (root) · папка <code>{esc(s['cwd'])}</code>\n"
              f"Каждое твоё сообщение — команда. <code>cd</code> запоминается.\n"
              f"Таймаут команды {EXEC_TIMEOUT} с, интерактивные программы (nano, top без -b) не работают.\n"
              "Пароли в команде не пиши: они останутся в чате, а программа может показать их в списке процессов.\n"
              f"/exit — выйти, /lock — выйти и закрыть доступ.", term_kb())


def run_cmd(cid, uid, cmd, confirmed=False):
    s = sess(uid)
    cmd = command_ok(cmd)
    if not cmd:
        return
    first = os.path.basename(cmd.split()[0])
    if first in INTERACTIVE and not (first == "top" and "-b" in cmd):
        send(cid, f"⚠️ <code>{esc(first)}</code> — интерактивная программа, тут не заработает.\n"
                              "Вместо top: <code>top -bn1 | head -30</code>, вместо nano/less: <code>cat файл</code>.")
        return
    if not confirmed and DANGER.search(cmd):
        send(cid, f"⚠️ <b>Опасная команда</b>\n<code>{esc(cmd[:500])}</code>\nТочно выполнить?",
                         confirm_kb(("exec", cmd)))
        return
    if s["busy"]:
        send(cid, "⏳ Предыдущая команда ещё выполняется.")
        return
    s["busy"] = True
    try:
        m = send(cid, f"<code>{esc(s['cwd'])}# {esc(cmd[:300])}</code>\n⏳ выполняется…")
        threading.Thread(target=_exec_worker, args=(m, uid, cmd), daemon=True).start()
    except Exception:
        s["busy"] = False   # иначе терминал навсегда остался бы «занят»
        raise


def _exec_worker(m, uid, cmd):
    s = sess(uid)
    try:
        t0 = time.time()
        rc, out = srvctl("exec", s["cwd"], timeout=EXEC_TIMEOUT + 20, inp=cmd)
        code = None
        mm = re.search(r"\n?__SRVBOT__ (\d+) (/[^\n]*)\s*$", out)
        if mm:
            code = int(mm.group(1))
            s["cwd"] = mm.group(2).strip() or s["cwd"]
            out = out[:mm.start()]
        elif rc == 3:
            out = "Терминал выключен на сервере: ALLOW_ADMIN=0 в /etc/srvbot/policy"
        out = ANSI.sub("", out).rstrip()
        status = "✅" if code == 0 else (f"❌ код {code}" if code is not None else "⚠️ прервано (таймаут или ошибка)")
        head = f"<code>{esc(s['cwd'])}# {esc(cmd[:300])}</code>\n"
        tail = f"\n{status} · {time.time() - t0:.1f} с"
        if len(out) > 3500:
            show(m, head + f"📎 Вывод большой ({len(out)} символов) — отправляю файлом." + tail)
            send_file(m.chat.id, out, "output.txt")
        else:
            show(m, head + pre(out or "(пусто)") + tail)
    except Exception as e:  # noqa: BLE001
        log.exception("exec")
        safe(show, m, error_text(e))
    finally:
        s["busy"] = False


@route("term", pin=True)
def terminal(ctx):
    sess(ctx.uid)["ai"] = False
    term_on(ctx.msg, ctx.uid)


@route("term:off")
def terminal_off(ctx):
    lock(ctx.uid)
    ctx.show("🔒 Терминал закрыт, доступ заблокирован.", main_kb())


@route("tq", str, pin=True, pin_then="term")
def quick(ctx, cmd):
    run_cmd(ctx.cid, ctx.uid, cmd)


@action("exec", pin=True)
def do_exec(ctx, cmd):
    ctx.show("▶️ Выполняю…")
    run_cmd(ctx.cid, ctx.uid, cmd, confirmed=True)


@command("sh")
def c_sh(m):
    uid = m.from_user.id
    if unlocked(uid):
        run_cmd(m.chat.id, uid, (m.text or "").partition(" ")[2])
    else:
        require_unlock(send(m.chat.id, "🔒"), uid, "term")
