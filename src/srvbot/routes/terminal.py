"""Терминал root (после PIN)."""
import logging
import os
import re
import threading
import time

from ..auth import confirm_kb, lock, require_unlock, sess, set_mode, unlocked
from ..config import EXEC_TIMEOUT
from ..router import action, command, route
from ..shell import srvctl
from ..text import ANSI, esc, lost_symbols, pre
from ..tg import BACK, error_text, kb, safe, send, send_file, show
from ..validators import command_ok
from .menu import main_kb

log = logging.getLogger("srvbot")

# Страховка от опечаток, а не защита: переспрашиваем, но обойти её можно. От чужого защищают PIN и ALLOW_ADMIN=0
DANGER = re.compile(
    r"(?<![\w-])rm\s(?=[^;&|\n]*(?<=\s)(-[a-z]*r|--recursive\b))"          # любое рекурсивное удаление
    r"|\bfind\b[^;&|\n]*\s-(delete\b|(exec|ok)(dir)?\s+(\S*/)?(rm|shred|unlink)\b)|\bxargs\b[^;&|\n]*\b(rm|shred)\b"
    r"|\bmkfs|\bdd\b[^\n]*\bof=/dev/|\bwipefs|\bfdisk|\bparted|\bshred\b|>\s*/dev/([sv]d|nvme)"
    r"|>\s*/(etc|boot)/|\b(mv|truncate)\s[^;&|\n]*(?<=\s)/(etc|usr|var|boot|bin|sbin|lib|lib64|root|home|opt)(/|\s|$)"
    r"|:\(\)\s*\{|(?:^|[;&|(]\s*|\bsudo\s+)(shutdown|poweroff|halt|reboot|userdel|passwd|init\s+[06])(?![\w.-])"
    r"|\bufw\s+(--force\s+)?(disable|reset)|\bip6?tables\s+-F|\bnft\s+flush"
    r"|\bsystemctl\s+(stop|disable|mask)\s[^;&|\n]*\b(ssh|sshd|srvbot)\b"
    r"|\bch(mod|own)\s[^;&|\n]*(?<=\s)(-[a-z]*r|--recursive\b)"
    r"|\bdocker\s+(system|volume|image|container)\s+prune|\bdocker\s+volume\s+rm|\bdrop\s+(database|table)\b", re.I)
INTERACTIVE = {"nano", "vim", "vi", "htop", "less", "more", "watch", "man", "mc", "ssh", "top", "screen", "tmux", "su"}


def term_kb():
    return kb([[("df -h", "tq:df -h"), ("free -h", "tq:free -h"), ("uptime", "tq:uptime")],
               [("top", "tq:top -bn1 | head -25"), ("docker ps", "tq:docker ps"), ("ip a", "tq:ip -br a")],
               [("🔒 Выйти и закрыть", "term:off"), BACK]])


def term_on(msg, uid):
    s = sess(uid)
    set_mode(uid, "term")
    show(msg, f"💻 <b>Терминал</b> (root) · папка <code>{esc(s['cwd'])}</code>\n"
              f"Каждое твоё сообщение — команда. <code>cd</code> запоминается.\n"
              f"Таймаут команды {EXEC_TIMEOUT} с, интерактивные программы (nano, top без -b) не работают.\n"
              "Пароли в команде не пиши: они останутся в чате, а программа может показать их в списке процессов.\n"
              "Любая кнопка или команда другого раздела закрывает терминал.\n"
              f"/exit — выйти, /lock — выйти и закрыть доступ.", term_kb())


LONG = 4000   # длиннее Telegram режет сам, и каждый кусок выполнился бы отдельной командой


def run_message(m, cmd):
    """Команда из сообщения. Искажённую по дороге не выполняем."""
    if len(cmd) >= LONG:
        set_mode(m.from_user.id)
        send(m.chat.id, "⚠️ Слишком длинно: Telegram делит такой текст на части, и они выполнились бы по отдельности. "
                        "Ничего не запустил и вышел из терминала. Пришли скрипт файлом через 📁 Файлы.", main_kb())
    elif lost_symbols(m):
        send(m.chat.id, "⚠️ Telegram превратил часть команды в оформление и убрал символы (<code>`</code>, <code>**</code>, "
                        "<code>__</code> или <code>||</code>). Ничего не запустил.\n"
                        "Выдели команду целиком, выбери «Моноширинный» и отправь снова.")
    else:
        run_cmd(m.chat.id, m.from_user.id, cmd)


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
                         confirm_kb(("exec", cmd), "term"))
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
    term_on(ctx.msg, ctx.uid)


@route("term:off")
def terminal_off(ctx):
    lock(ctx.uid)
    ctx.show("🔒 Терминал закрыт, доступ заблокирован.", main_kb())


@route("tq", str, pin=True, pin_then="term", keep=True)
def quick(ctx, cmd):
    run_cmd(ctx.cid, ctx.uid, cmd)


@action("exec", pin=True, keep=True)
def do_exec(ctx, cmd):
    ctx.show("▶️ Выполняю…")
    run_cmd(ctx.cid, ctx.uid, cmd, confirmed=True)


@command("sh", keep=True)
def c_sh(m):
    uid = m.from_user.id
    if unlocked(uid):
        run_message(m, (m.text or "").partition(" ")[2])
    else:
        require_unlock(send(m.chat.id, "🔒"), uid, "term")
