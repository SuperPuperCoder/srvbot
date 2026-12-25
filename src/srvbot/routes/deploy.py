"""Деплой ботов из реестра: новая версия из zip и откат."""
import logging
import re

from ..auth import confirm_kb
from ..config import BOTS, DEPLOY, MANAGED
from ..router import action, ask_input, on_input, route
from ..services.systemd import ICON, units_show
from ..shell import run_raw, srvctl
from ..text import esc, human, pre, to_int
from ..tg import BACK, bg, kb, rk, send, show
from ..validators import BadInput, matches

log = logging.getLogger("srvbot")


def BOT(v):   # noqa: N802 — конвертер, как choice(...), но по живому реестру
    if v not in DEPLOY:
        raise BadInput("Такого бота в реестре нет.", ("⬅️ Деплой", "dp"))
    return v


BACKUP = matches(r"(?!\.)[A-Za-z0-9._-]{1,80}")


def dp_screen(msg):
    st = units_show(MANAGED)
    lines, rows = [], []
    for t, title in DEPLOY.items():
        units = BOTS[t]["units"]
        state = " ".join(f"{ICON.get(st.get(u, {}).get('ActiveState'), '⚪')} {u}" for u in units)
        _, b = srvctl("backups", t)
        last = b.splitlines()[0].split("\t")[0] if b.strip() else ""
        m = re.search(r"-(\d{8})-(\d{4})", last)
        when = f"{m.group(1)[6:8]}.{m.group(1)[4:6]} {m.group(2)[:2]}:{m.group(2)[2:]}" if m else "нет"
        lines.append(f"<b>{esc(title)}</b>: {esc(state)}\n   последний бэкап: {when}")
        rows.append([(f"🚀 {title}: новая версия", f"dpu:{t}"), ("⏪ Откат", f"dpb:{t}")])
    rows.append([BACK])
    if not BOTS:
        lines.append("Ботов в реестре нет. Подключить: <code>bash inst.sh add</code> на сервере.")
    show(msg, "🚀 <b>Деплой ботов</b>\n\n" + "\n".join(lines) +
         "\n\nКак обновить: «новая версия» → пришли zip с кодом бота. Я сделаю бэкап, заменю файлы "
         "(твои .env, базы и config/*.json не трогаю), поставлю зависимости, если поменялся requirements.txt, "
         "и перезапущу. Если бот не поднимется — сам откачу назад.", kb(rows))


def dp_backups(msg, t):
    _, out = srvctl("backups", t)
    rows = []
    for line in out.splitlines()[:5]:
        name, _, size = line.partition("\t")
        m = re.search(r"-(\d{8})-(\d{6})", name)
        if m:
            d, tm = m.groups()
            rows.append([(f"⏪ {d[6:]}.{d[4:6]}.{d[:4]} {tm[:2]}:{tm[2:4]} · {human(to_int(size))}",
                          f"dpr:{t}:{name}")])
    rows.append([("⬅️ Деплой", "dp"), BACK])
    show(msg, f"⏪ <b>Бэкапы {esc(DEPLOY[t])}</b>\n" + ("Выбери версию, к которой откатиться:" if rows[:-1]
                                                       else "Бэкапов ещё нет — они появятся при первом деплое."),
         kb(rows))


def deploy_run(msg, uid, a):
    kind, t = a[0], a[1]
    if kind == "deploy":
        show(msg, f"⏳ Деплой {esc(DEPLOY[t])}… бэкап → замена → зависимости → запуск. Это может занять пару минут.")
        rc, out, err = run_raw(["deploy", t], 1900, a[2])
    else:
        show(msg, f"⏳ Откатываю {esc(DEPLOY[t])}…")
        rc, out, err = run_raw(["rollback", t, a[2]], 600)
    text = (out.decode("utf-8", "replace") + ("\n" + err if err else "")).strip()
    res = re.findall(r"^RESULT (\w+)", text, re.M)
    res = res[-1] if res else "fail"
    body = "\n".join(line for line in text.splitlines() if not line.startswith("RESULT "))
    head = {"ok": "✅ <b>Готово</b>", "rolledback": "⏪ <b>Новая версия не запустилась — откатил назад</b>, бот работает "
                                                    "на прежней версии"}.get(res, "❌ <b>Не получилось</b>")
    log.info("deploy %s %s → %s", kind, t, res)
    show(msg, f"🚀 {esc(DEPLOY[t])}: {head}\n" + pre(body, 3000),
         kb([[("📜 Логи", f"lg:{rk(BOTS[t]['units'][-1])}"), ("⏪ Бэкапы", f"dpb:{t}")],
             [("⬅️ Деплой", "dp"), BACK]]))


@route("dp")
def deploy(ctx):
    dp_screen(ctx.msg)


@route("dpb", BOT)
def backups(ctx, name):
    dp_backups(ctx.msg, name)


@route("dpu", BOT, pin=True)
def new_version(ctx, name):
    ask_input(ctx, "deploy", f"📦 Пришли zip-архив новой версии <b>{esc(DEPLOY[name])}</b> "
                             "(как документ, до 20 МБ).", name, "dp")


@route("dpr", BOT, BACKUP, pin=True)
def ask_rollback(ctx, name, backup):
    ctx.show(f"⏪ Откатить <b>{esc(DEPLOY[name])}</b> к версии <code>{esc(backup)}</code>?\n"
             "Вернётся код. Базы, .env, токены и config/*.json останутся текущими. "
             "Перед откатом сохраню полную копию того, что есть.", confirm_kb(("rollback", name, backup), f"dpb:{name}"))


@on_input("deploy", pin=True, file=True)
def archive_input(m, _, name):
    """Сам архив принимает receive_archive (см. messages.py) — здесь только тип ожидания."""


def receive_archive(cid, name, filename, data):
    send(cid, f"Развернуть <b>{esc(filename)}</b> ({human(len(data))}) как новую версию <b>{esc(DEPLOY[name])}</b>?\n"
              "Сначала сделаю бэкап, при неудаче откачу автоматически.", confirm_kb(("deploy", name, data), "dp"))


@action("deploy", pin=True)
def do_deploy(ctx, name, data):
    bg(deploy_run, ctx.msg, ctx.uid, ("deploy", name, data))


@action("rollback", pin=True)
def do_rollback(ctx, name, backup):
    bg(deploy_run, ctx.msg, ctx.uid, ("rollback", name, backup))
