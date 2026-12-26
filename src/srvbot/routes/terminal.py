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
from ..text import ANSI, esc, fits, lost_symbols, pre, tg_len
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
    r"|:\(\)\s*\{|(?:^|[;&|(]\s*|\bsudo\s+)(?:/\S{0,40}/)?(shutdown|poweroff|halt|reboot|userdel|passwd|init\s+[06])(?![\w.-])"
    r"|\bufw\s+(--force\s+)?(disable|reset)|\bip6?tables\s[^;&|\n]*(?<=\s)(-F|--flush)\b|\bnft\s+flush"
    r"|\bsystemctl\s+(-\S+\s+)*(reboot|poweroff|halt|kexec|rescue|emergency|isolate|soft-reboot)\b"
    r"|\bsystemctl\s+(stop|disable|mask)\s[^;&|\n]*\b(ssh|sshd|srvbot)\b"
    r"|\bch(mod|own)\s[^;&|\n]*(?<=\s)(-[a-z]*r|--recursive\b)"
    r"|\bdocker\s+(system|volume|image|container)\s+prune|\bdocker\s+volume\s+rm|\bdrop\s+(database|table)\b", re.I)
# Команда идёт отдельной службой: когда она заканчивается, systemd закрывает и всё, что она оставила в фоне
BACKGROUND = re.compile(r"\b(nohup|disown|setsid)\b|(?<![&>|])&\s*$")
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


# Длинный текст Telegram делит сам, и каждый кусок выполнился бы отдельной командой. Приложения режут по пустой
# строке где угодно от половины лимита (4096), поэтому подозрителен любой кусок от 2048
LONG = 2048


def run_message(m, cmd, back=None):
    """Команда из сообщения. Искажённую по дороге не выполняем. back — режим, в который вернуться после PIN."""
    uid = m.from_user.id
    if tg_len(m.text or "") >= LONG:   # вместе с «/sh »: делится всё сообщение
        set_mode(uid)
        send(m.chat.id, f"⚠️ Слишком длинно (предел — {LONG} символов): Telegram делит такой текст, и части выполнились бы по отдельности. "
                        "Ничего не запустил и вышел из терминала. Пришли скрипт файлом через 📁 Файлы.", main_kb())
    elif lost_symbols(m):
        send(m.chat.id, "⚠️ Telegram превратил часть команды в оформление и убрал символы (<code>`</code>, <code>**</code>, "
                        "<code>__</code> или <code>||</code>). Ничего не запустил.\n"
                        "Выдели команду целиком, выбери «Моноширинный» и отправь снова.")
    elif unlocked(uid):
        run_cmd(m.chat.id, uid, cmd)
    elif command_ok(cmd):   # после PIN выполним именно её
        require_unlock(send(m.chat.id, "🔒"), uid, "tq:" + cmd, back)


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
        if BACKGROUND.search(cmd):
            send(cid, "ℹ️ Фоновые программы закроются вместе с командой, <code>nohup</code> и <code>&amp;</code> не помогут. "
                      "Чтобы программа осталась работать: <code>systemd-run --collect программа</code>")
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
        elif rc == 0:   # команда заменила собой оболочку (exec …)
            code = 0
        elif rc == 3:
            out = "Терминал выключен на сервере: ALLOW_ADMIN=0 в /etc/srvbot/policy"
        out = ANSI.sub("", out).rstrip()
        status = "✅" if code == 0 else (f"❌ код {code}" if code is not None else "⚠️ прервано (таймаут или ошибка)")
        head = f"<code>{esc(s['cwd'])}# {esc(cmd[:300])}</code>\n"
        tail = f"\n{status} · {time.time() - t0:.1f} с"
        if not fits(out):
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
    cmd = (m.text or "").partition(" ")[2].strip()
    if cmd:
        run_message(m, cmd)
    else:
        send(m.chat.id, "Использование: <code>/sh команда</code>", kb([[("💻 Терминал", "term"), BACK]]))
