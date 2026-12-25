"""Главное меню."""
from ..auth import lock, sess, unlocked
from ..config import HOST
from ..router import command, route
from ..services import ai
from ..text import esc
from ..tg import kb, send


def menu_text(uid=None):
    lock = "🔓 доступ открыт" if uid and unlocked(uid) else "🔒 терминал закрыт"
    return f"🖥 <b>{esc(HOST)}</b> · {lock}\nВыбери раздел:"


def main_kb():
    return kb([[("📊 Статус", "st"), ("📈 Мониторинг", "mon:1")],
               [("🤖 Службы", "sv"), ("⚙️ Процессы", "ps:cpu")],
               [("🐳 Docker", "dock"), ("📁 Файлы", "files")],
               [("🌐 Сеть", "net"), ("🧱 Фаервол", "fw")],
               [("🛡 Безопасность", "sec"), ("🧹 Обслуживание", "maint")],
               [("🔄 Обновления", "upd"), ("🗓 Расписание", "sch")],
               [("🚀 Деплой", "dp"), ("💻 Терминал", "term")],
               [("📜 Логи", "logs"), ("🔁 Перезагрузка", "ask:reboot")],
               [("🧠 ИИ", "ai")] if ai.enabled() else []])


@route("menu")
def menu(ctx):
    ctx.show(menu_text(ctx.uid), main_kb())


@route("pin:cancel")
def pin_cancel(ctx):
    sess(ctx.uid)["await_pin"] = None
    menu(ctx)


@command("start", "menu", "help")
def c_menu(m):
    s = sess(m.from_user.id)
    s["term"] = s["ai"] = False
    s["await"] = s["await_pin"] = None
    send(m.chat.id, menu_text(m.from_user.id), main_kb())


@command("exit")
def c_exit(m):
    s = sess(m.from_user.id)
    s["term"] = s["ai"] = False
    send(m.chat.id, "Вышел из терминала и чата с ИИ. Если вводился PIN, доступ ещё открыт (/lock — закрыть).",
         main_kb())


@command("lock")
def c_lock(m):
    lock(m.from_user.id)
    send(m.chat.id, "🔒 Доступ закрыт.", main_kb())
