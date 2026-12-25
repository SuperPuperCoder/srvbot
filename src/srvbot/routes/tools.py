"""Сетевые инструменты: ping, трассировка, DNS, SSL, скорость."""
from ..config import redact
from ..router import ask_input, on_input, route
from ..services.net_tools import TOOL_FN, tool_myip, tool_speed
from ..text import esc
from ..tg import BACK, bg, kb, send, show
from ..validators import BadInput, choice

TOOLS = {
    "ping": ("📶 Ping", "Куда пинговать? Домен или IP, например <code>google.com</code>"),
    "trace": ("🧭 Трассировка", "До какого узла построить маршрут? Например <code>1.1.1.1</code>"),
    "port": ("🔌 Проверить порт", "Хост и порт через пробел, например <code>example.com 443</code>"),
    "dns": ("🔎 DNS", "Какой домен (или IP для обратного запроса)?"),
    "ssl": ("🔐 SSL-сертификат", "Домен (и порт, если не 443): <code>example.com</code> или <code>example.com 8443</code>"),
}


def tools_screen(msg):
    rows = [[(TOOLS[k][0], f"tl:{k}") for k in ("ping", "trace")],
            [(TOOLS[k][0], f"tl:{k}") for k in ("port", "dns")],
            [(TOOLS["ssl"][0], "tl:ssl"), ("⚡ Скорость", "tl:speed")],
            [("🌍 Внешний IP", "tl:myip"), ("⬅️ Сеть", "net"), BACK]]
    show(msg, "🧰 <b>Сетевые инструменты</b>\nВсё выполняется с сервера.", kb(rows))


def tool_run(cid, fn, *a):
    m = send(cid, "⏳ Выполняю…")
    try:
        res = fn(*a)
    except Exception as e:  # noqa: BLE001
        res = "❌ " + esc(redact(str(e)))
    show(m, res, kb([[("🧰 Инструменты", "tools"), BACK]]))


@route("tools")
def tools(ctx):
    tools_screen(ctx.msg)


@route("tl:speed")
def speed(ctx):
    bg(tool_run, ctx.cid, tool_speed)


@route("tl:myip")
def my_ip(ctx):
    bg(tool_run, ctx.cid, tool_myip)


@route("tl", choice(*TOOLS))
def tool(ctx, name):
    ask_input(ctx, "tool", TOOLS[name][1], name, "tools")


@on_input("tool")
def tool_input(m, text, name):
    if not text:
        raise BadInput("пустой запрос")
    bg(tool_run, m.chat.id, TOOL_FN[name], text)
