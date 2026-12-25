"""Обычные сообщения: PIN, ответы на вопросы бота, команды терминала, вопросы ИИ, документы."""
import logging
import os
import time

from ..auth import pin_ok, require_unlock, sess, unlocked
from ..config import SESSION_TTL
from ..router import dispatch, feed_text, guarded
from ..tg import bot, kb, notify, safe, send
from ..validators import BadInput, path_ok
from .ai import ask_ai
from .deploy import receive_archive
from .files import receive_file
from .menu import main_kb, menu_text
from .terminal import run_cmd

log = logging.getLogger("srvbot")
MAX_FILE = 20 * 1024 * 1024


def handle_pin(m):
    uid, s = m.from_user.id, sess(m.from_user.id)
    then = s["await_pin"]
    s["await_pin"] = None
    safe(bot.delete_message, m.chat.id, m.message_id)
    if s["block"] > time.time():
        send(m.chat.id, "⛔ Вход временно заблокирован.")
        return
    if pin_ok((m.text or "").strip()):
        s["fails"], s["until"] = 0, time.time() + SESSION_TTL
        log.info("PIN принят uid=%s", uid)
        m2 = send(m.chat.id, "🔓 Доступ открыт на 15 минут. /lock — закрыть сразу.")
        dispatch(m2, uid, then)
        return
    s["fails"] += 1
    log.warning("неверный PIN uid=%s (%s)", uid, s["fails"])
    if s["fails"] >= 3:
        s["fails"], s["block"] = 0, time.time() + 900
        notify("⛔ <b>Трижды введён неверный PIN</b>. Вход в терминал заблокирован на 15 минут.")
    else:
        send(m.chat.id, f"❌ Неверный PIN. Осталось попыток: {3 - s['fails']}",
                         kb([[("🔁 Ещё раз", then or "menu"), ("❌ Отмена", "menu")]]))


@bot.message_handler(content_types=["document"])
@guarded
def on_document(m):
    uid, cid, s = m.from_user.id, m.chat.id, sess(m.from_user.id)
    waiting = s["await"]
    if not waiting or waiting[0] not in ("upload", "deploy", "edit"):
        send(cid, "Файл получил, но не знаю, что с ним делать. Сначала выбери: 📁 Файлы → «Загрузить сюда» "
                  "или 🚀 Деплой → «новая версия».", main_kb())
        return
    if not unlocked(uid):
        require_unlock(send(cid, "🔒"), uid, "menu")
        return
    doc = m.document
    if doc.file_size and doc.file_size > MAX_FILE:
        send(cid, "❌ Больше 20 МБ — Telegram не даёт ботам скачивать такие файлы. Загрузи через scp.")
        return
    data = bot.download_file(bot.get_file(doc.file_id).file_path)   # при ошибке сети ожидание не сбрасываем
    kind, target, _ = waiting
    name = os.path.basename((doc.file_name or "").replace("\\", "/")).strip()
    if name in ("", ".", ".."):
        name = "upload.bin"
    if kind == "deploy":
        if not data.startswith(b"PK"):
            send(cid, "❌ Это не zip-архив. Пришли другой файл.")
            return
        s["await"] = None
        receive_archive(cid, target, name, data)
        return
    try:
        path = target if kind == "edit" else path_ok(target.rstrip("/") + "/" + name)
    except BadInput:
        send(cid, "❌ Недопустимое имя файла. Переименуй и пришли ещё раз.")
        return
    s["await"] = None
    receive_file(cid, path, data)


@bot.message_handler(func=lambda m: True, content_types=["text"])
@guarded
def on_text(m):
    uid, s = m.from_user.id, sess(m.from_user.id)
    if s["await_pin"] is not None:
        handle_pin(m)
    elif s["await"] is not None:
        feed_text(m, s["await"])
    elif s["term"]:
        if unlocked(uid):
            run_cmd(m.chat.id, uid, m.text or "")
        else:
            require_unlock(send(m.chat.id, "🔒"), uid, "term")
    elif s["ai"]:
        ask_ai(m.chat.id, uid, m.text or "")
    else:
        send(m.chat.id, menu_text(uid), main_kb())
