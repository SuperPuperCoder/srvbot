"""Связь с Telegram: бот, пулы потоков, клавиатуры, отправка сообщений."""
import io
import logging
import secrets
import socket
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import telebot
from telebot import types
from telebot.apihelper import ApiTelegramException

from .config import ADMINS, TG_IPV6, TOKEN, redact
from .text import cut, esc, plain

log = logging.getLogger("srvbot")


# Раньше часть нажатий висела по 15–60 с: у каждого потока telebot было своё соединение,
# раз в 10 минут оно пересоздавалось, и новое сначала пыталось идти по IPv6, который у
# сервера до Telegram не работает. Теперь: одно общее постоянное соединение (пул) и IPv4.
# TG_IPV6=auto (по умолчанию) — IPv4, если он работает; on — как решит система; off — только IPv4.
def can_connect(family, host="api.telegram.org", timeout=3):
    try:
        addrs = socket.getaddrinfo(host, 443, family, socket.SOCK_STREAM)
    except OSError:
        return False
    for *_, sa in addrs[:2]:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(sa)
                return True
        except OSError:
            continue
    return False


def setup_network():
    import requests
    import urllib3.util.connection as uc
    from requests.adapters import HTTPAdapter
    note = ""
    if TG_IPV6 == "off" or (TG_IPV6 == "auto" and can_connect(socket.AF_INET)):
        uc.allowed_gai_family = lambda: socket.AF_INET
        note = "IPv4"
    elif TG_IPV6 == "auto":
        note = "IPv6 (IPv4 недоступен)"
    sess_ = requests.Session()
    sess_.mount("https://", HTTPAdapter(pool_connections=1, pool_maxsize=16, max_retries=1))
    telebot.apihelper.session = sess_            # один пул на все потоки — соединения всегда «тёплые»
    telebot.apihelper.SESSION_TIME_TO_LIVE = None
    telebot.apihelper.CONNECT_TIMEOUT = 5        # зависшее соединение не держит кнопку 15 с
    return note


bot = telebot.TeleBot(TOKEN, parse_mode="HTML", num_threads=8)
# Постоянные потоки вместо нового потока на каждое нажатие
ANSWER_POOL = ThreadPoolExecutor(2, thread_name_prefix="answer")
BG_POOL = ThreadPoolExecutor(8, thread_name_prefix="bg")


def safe(fn, *a):
    try:
        fn(*a)
    except Exception as e:  # noqa: BLE001
        log.debug("пропущено: %s", redact(str(e)))


def error_text(e):
    return "❌ Ошибка: " + esc(redact(str(e))[:1000] or type(e).__name__)


def bg(fn, *a):
    """Долгие действия — в отдельном потоке, чтобы бот не подвисал."""
    def w():
        try:
            fn(*a)
        except Exception as e:  # noqa: BLE001
            log.exception("фон")
            safe(notify, error_text(e))
    BG_POOL.submit(w)


# ---- клавиатуры
BACK = ("⬅️ Меню", "menu")


def kb(rows):
    m = types.InlineKeyboardMarkup()
    for row in rows:
        good = []
        for t, d in row:
            if 0 < len(d.encode()) <= 64:   # из-за одной длинной кнопки Telegram отверг бы всё сообщение
                good.append(types.InlineKeyboardButton(t, callback_data=d))
            else:
                log.warning("кнопка пропущена, данные не влезают в 64 байта: %s", d[:80])
        if good:
            m.row(*good)
    return m


# Короткие ключи для длинных имён в кнопках (лимит callback_data — 64 байта). Префикс свой у каждого
# запуска: иначе после перезапуска старая кнопка указала бы на чужой файл или службу.
_reg, _rev = {}, {}
_reg_lock = threading.Lock()
_boot = secrets.token_hex(3)


def rk(name):
    with _reg_lock:
        k = _rev.get(name)
        if k is None:
            k = f"{_boot}{len(_reg):x}"
            _reg[k], _rev[name] = name, k
        return k


def lookup(key):
    return _reg.get(key)


# ---- отправка
def _bad_markup(e):
    return "can't parse entities" in str(e)


def send(cid, text, markup=None):
    """Сообщение с разметкой; если Telegram её не принял — тем же текстом без разметки."""
    text = cut(text)
    try:
        return bot.send_message(cid, text, reply_markup=markup, disable_web_page_preview=True)
    except ApiTelegramException as e:
        if not _bad_markup(e):
            raise
        return bot.send_message(cid, plain(text), reply_markup=markup, disable_web_page_preview=True, parse_mode="")


_undelivered = deque(maxlen=50)


def notify(text, markup=None):
    for a in ADMINS:
        _notify_one(a, text, markup)


def _notify_one(admin, text, markup):
    try:
        send(admin, text, markup)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("не удалось отправить %s: %s", admin, redact(str(e)))
        # отказ самого Telegram (бот заблокирован) повторять незачем, а обрыв связи и перегрузка пройдут
        if not isinstance(e, ApiTelegramException) or e.error_code == 429 or e.error_code >= 500:
            _undelivered.append((admin, text, markup))
        return False


def resend_undelivered():
    """Досылает уведомления, которые не ушли из-за сети: иначе падение службы осталось бы незамеченным."""
    for _ in range(len(_undelivered)):
        if not _notify_one(*_undelivered.popleft()):
            break


def show(msg, text, markup=None):
    """Меняет сообщение на месте; если нельзя (старое, удалено) — присылает новое."""
    try:
        bot.edit_message_text(cut(text), msg.chat.id, msg.message_id, reply_markup=markup,
                              disable_web_page_preview=True)
        return msg
    except ApiTelegramException as e:
        if "message is not modified" in str(e):
            return msg
    return send(msg.chat.id, text, markup)


def send_file(cid, data, name, caption=""):
    """Подпись — обычный текст: имя файла с «<» Telegram принял бы за разметку. Пустой файл он не принимает."""
    f = io.BytesIO(data if isinstance(data, bytes) else data.encode("utf-8"))
    try:
        bot.send_document(cid, types.InputFile(f, file_name=name), caption=caption[:1000], parse_mode="")
    except (AttributeError, TypeError):
        f.name = name
        bot.send_document(cid, f, caption=caption[:1000], parse_mode="")
