"""Запуск: логи, сеть, регистрация роутов, фоновые потоки, опрос Telegram."""
import logging
import os
import threading
import time

import psutil
from telebot import types

from .config import STATE_DIR, redact

log = logging.getLogger("srvbot")
READY_AFTER = 60
READY_FILE = os.path.join(STATE_DIR, "ready")   # тот же путь — READY в inst.sh

COMMANDS = [("menu", "Панель управления"), ("status", "Состояние сервера"), ("ai", "Спросить ИИ"),
            ("ps", "Процессы (/ps имя — поиск)"), ("sh", "Выполнить команду (PIN)"),
            ("security", "Проверка безопасности"), ("report", "Отчёт сейчас"), ("unban", "Разбанить IP"),
            ("update", "Обновить самого бота"), ("exit", "Выйти из терминала и чата с ИИ"), ("lock", "Закрыть доступ (PIN)")]


class RedactFormatter(logging.Formatter):
    """В журнал не попадают токен бота и ключ API, даже внутри трассировок."""

    def format(self, record):
        return redact(super().format(record))


def setup_logging():
    h = logging.StreamHandler()
    h.setFormatter(RedactFormatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[h], force=True)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    for x in logging.getLogger("TeleBot").handlers:   # у telebot свой обработчик, мимо корневого
        x.setFormatter(RedactFormatter("%(levelname)s %(message)s"))


def startup(net_note):
    from . import VERSION
    from .routes.menu import main_kb
    from .routes.selfupdate import started_note
    from .state import STATE, boot_id, save_state
    from .text import fmt_td
    from .tg import notify
    up = time.time() - psutil.boot_time()
    asked = STATE.pop("reboot_requested", None)
    boot, seen = boot_id(), STATE.get("boot")
    STATE["boot"] = boot
    if up < 600 and boot != seen:   # второй раз за ту же загрузку — это перезапустился только бот
        text = "🟢 <b>Сервер загрузился</b>" + (" после перезагрузки из бота" if asked else "")
        text += f"\nАптайм: {fmt_td(up)}. Через полторы минуты проверю службы."
    else:
        text = f"🟢 srvbot {VERSION} запущен · аптайм сервера {fmt_td(up)}"
    text += started_note()
    if net_note:
        text += f" · связь: {net_note}"
    save_state()
    notify(text, main_kb())


def report_ready():
    """Установщик ждёт эту отметку: версия, которая падает через полминуты, не должна считаться рабочей."""
    from .routes.selfupdate import confirmed
    from .tg import bot
    time.sleep(READY_AFTER)
    while True:
        try:
            bot.get_me()
            break
        except Exception:  # noqa: BLE001
            time.sleep(10)
    try:
        with open(READY_FILE + ".tmp", "w", encoding="ascii") as f:
            f.write(os.environ.get("INVOCATION_ID", ""))   # номер запуска от systemd: старая отметка не подойдёт
        os.replace(READY_FILE + ".tmp", READY_FILE)
    except OSError as e:
        log.warning("отметка о запуске не записана: %s", e)
        return
    confirmed()


def main():
    setup_logging()
    os.makedirs(STATE_DIR, exist_ok=True)
    from . import routes
    from .services import ai, caches, metrics, monitor
    from .tg import bot, safe, setup_network
    net_note = setup_network()
    log.info("%s готов, связь с Telegram: %s", routes.__name__, net_note or "системная")
    safe(bot.set_my_commands, [types.BotCommand(*c) for c in COMMANDS if c[0] != "ai" or ai.enabled()])
    for target in (metrics.sampler, caches.refresher, monitor.monitor, monitor.keepalive, report_ready):
        threading.Thread(target=target, name=target.__name__, daemon=True).start()
    startup(net_note)
    bot.infinity_polling(timeout=30, long_polling_timeout=25, skip_pending=True,
                         allowed_updates=["message", "callback_query"])
