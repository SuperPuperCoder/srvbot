"""Фаервол ufw."""
import re

from ..auth import confirm_kb
from ..config import PANEL_PORT
from ..router import action, ask_input, on_input, route
from ..services.caches import AUDIT
from ..services.ufw import ufw_rules
from ..shell import srvctl
from ..text import esc
from ..tg import BACK, bg, kb, send, show
from ..validators import BadInput, integer, network, parse_rule_input, port_ok

STATE_RU = {True: "включён ✅", False: "ВЫКЛЮЧЕН ⚠️, правила не действуют", None: "состояние неизвестно ❓"}
FW_BACK = [[("🧱 Фаервол", "fw"), BACK]]


def fw_screen(msg):
    active, rules = ufw_rules()
    lines = []
    for n, r in rules:
        icon = "🟢" if " ALLOW" in r else "🔴" if (" DENY" in r or " REJECT" in r) else "🟡"
        lines.append(f"{icon} {n}. {r}")
    panel_open = PANEL_PORT and any(re.match(rf"^{PANEL_PORT}(/tcp)?\s.*ALLOW IN\s+Anywhere", r) for _, r in rules)
    tip = (f"\n\n⚠️ Веб-панель (порт {PANEL_PORT}) открыта всему интернету. "
           f"Кнопка «🔒 Только мой IP» закроет её для всех, кроме тебя.") if panel_open else ""
    show(msg, f"🧱 <b>Фаервол ufw</b> — {STATE_RU[active]}\n\n"
              + esc("\n".join(lines) or ("правил нет" if active is not None else "Правила прочитать не удалось.")) + tip,
         kb([[("➕ Открыть порт", "fw:allow"), ("🚫 Закрыть порт", "fw:deny")],
             [("🔒 Только мой IP", "fw:only"), ("⛔ Забанить IP", "fw:ban")],
             [("🗑 Удалить правило", "fw:del"), ("🔄", "fw")],
             [("🚫 fail2ban", "f2b"), BACK]]))


@route("fw")
def firewall(ctx):
    fw_screen(ctx.msg)


def ask_rule(ctx, act):
    ask_input(ctx, "fw", f"{'➕ Открыть' if act == 'allow' else '🚫 Закрыть'} порт. Напиши:\n"
                         "<code>8443</code> — для всех (tcp+udp)\n<code>8443/tcp</code> — только tcp\n"
                         "<code>8443 1.2.3.4</code> — только для этого IP\n"
                         "<code>10000:10100/udp</code> — диапазон", act, "fw")


@route("fw:allow", pin=True)
def allow(ctx):
    ask_rule(ctx, "allow")


@route("fw:deny", pin=True)
def deny(ctx):
    ask_rule(ctx, "deny")


@route("fw:only", pin=True)
def only(ctx):
    ask_input(ctx, "fwonly", "🔒 Напиши порт и свой IP: <code>8443 1.2.3.4</code> — порт останется открытым только для этого IP.\n"
                             + (f"Только IP — будет порт веб-панели ({PANEL_PORT}).\n" if PANEL_PORT else "") +
                             "Свой IP можно узнать на ifconfig.me (с того устройства, откуда заходишь).", None, "fw")


@route("fw:ban", pin=True)
def ban(ctx):
    ask_input(ctx, "fwban", "⛔ Какой IP (или подсеть) заблокировать?", None, "fw")


@route("fw:del", pin=True)
def delete_list(ctx):
    _, rules = ufw_rules()
    rows = [[(f"🗑 {n}. {r[:45]}", f"fwd:{n}")] for n, r in rules[:90]]   # Telegram: до 100 кнопок
    ctx.show("Какое правило удалить?", rows + [[("⬅️ Фаервол", "fw")]])


@route("fwd", integer(1, 9999), pin=True)
def delete_ask(ctx, n):
    rule = dict(ufw_rules()[1]).get(str(n))
    if rule is None:
        raise BadInput("Такого правила уже нет.", ("🧱 Фаервол", "fw"))
    ctx.show(f"Удалить правило <b>{n}</b>: <code>{esc(rule)}</code>?", confirm_kb(("ufwdel", str(n), rule), "fw"))


@on_input("fw", pin=True)
def rule_input(m, text, act):
    proto, port, src = parse_rule_input(text)
    who = "всех" if src == "any" else src
    send(m.chat.id, f"{'Открыть' if act == 'allow' else 'Закрыть'} порт <b>{esc(port)}</b> ({esc(proto)}) "
                    f"для <b>{esc(who)}</b>?", confirm_kb(("ufwadd", act, proto, port, src), "fw"))


@on_input("fwonly", pin=True)
def only_input(m, text, _):
    p = text.split()
    if len(p) == 1 and PANEL_PORT:
        p = [PANEL_PORT, p[0]]
    if len(p) != 2:
        raise BadInput("нужно: порт и IP через пробел")
    port, ip = str(port_ok(p[0])), network(p[1])
    send(m.chat.id, f"Оставить порт <b>{port}</b> открытым только для <b>{esc(ip)}</b>?\n"
                    "Всем остальным порт закрою, в том числе адресам, которым ты открывал его раньше. ⚠️ Если IP указан неверно — потеряешь доступ к этому порту "
                    "(SSH и бот продолжат работать, правило можно удалить здесь же).",
         confirm_kb(("ufwrestrict", port, ip), "fw"))


@on_input("fwban", pin=True)
def ban_input(m, text, _):
    ip = network(text)
    if ip.endswith("/0"):
        raise BadInput("это весь интернет — так ты заблокируешь и себя")
    send(m.chat.id, f"Заблокировать весь трафик от <b>{esc(ip)}</b>?", confirm_kb(("ufwban", ip), "fw"))


def apply(ctx, *args):
    rc, out = srvctl(*args)
    icon = {0: "✅", 4: "⚠️"}.get(rc, "❌")   # 4 — правило записано, но результата не даёт
    ctx.show(f"{icon} {esc(out.splitlines()[-1] if out else 'нет ответа')}", FW_BACK)
    bg(AUDIT.refresh)


@action("ufwadd", pin=True)
def do_add(ctx, act, proto, port, src):
    apply(ctx, "ufwadd", act, proto, port, src)


@action("ufwrestrict", pin=True)
def do_restrict(ctx, port, ip):
    apply(ctx, "ufwrestrict", port, ip)


@action("ufwban", pin=True)
def do_ban(ctx, ip):
    apply(ctx, "ufwban", ip)


@action("ufwdel", pin=True)
def do_delete(ctx, n, rule):
    if dict(ufw_rules()[1]).get(n) != rule:   # номера сдвигаются после каждого удаления
        ctx.show("⌛ Правила изменились, выбери заново.", FW_BACK)
        return
    apply(ctx, "ufwdel", n)
