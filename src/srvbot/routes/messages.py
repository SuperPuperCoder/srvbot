"""Обычные сообщения: PIN, ответы на вопросы бота, команды терминала, вопросы ИИ, документы."""
import logging
import os

from ..auth import (like_pin, mode, pin_accepted, pin_blocked, pin_failed, pin_ok, require_unlock, set_mode,
                    unlocked)
from ..config import redact
from ..router import dispatch, feed_text, guarded
from ..tg import bot, kb, notify, send
from ..validators import BadInput, path_ok
from .ai import ask_ai
from .deploy import receive_archive
from .files import receive_file
from .menu import main_kb, menu_text
from .terminal import run_message

log = logging.getLogger("srvbot")
MAX_FILE = 20 * 1024 * 1024


def forget(m):
    """Удаляет сообщение с PIN. Не вышло — просит сделать это вручную."""
    try:
        bot.delete_message(m.chat.id, m.message_id)
    except Exception as e:  # noqa: BLE001
        log.warning("сообщение с PIN не удалилось: %s", redact(str(e)))
        send(m.chat.id, "⚠️ Не смог удалить сообщение с PIN. Удали его сам.")


def handle_pin(m):
    uid = m.from_user.id
    _, then, before = mode(uid, "pin")
    forget(m)
    if pin_blocked(uid):
        set_mode(uid)
        send(m.chat.id, "⛔ Вход временно заблокирован.")
        return
    if pin_ok((m.text or "").strip()):
        set_mode(uid, *(before or ()))
        pin_accepted(uid)
        log.info("PIN принят uid=%s", uid)
        m2 = send(m.chat.id, "🔓 Доступ открыт на 15 минут. /lock — закрыть сразу."
                  + ("" if then else "\nТеперь повтори то, что присылал."))
        if then:
            dispatch(m2, uid, then)
        return
    left = pin_failed(uid)
    log.warning("неверный PIN uid=%s, осталось попыток: %s", uid, left)
    if not left:
        set_mode(uid)
        notify("⛔ <b>Трижды введён неверный PIN</b>. Вход заблокирован на 15 минут.")
    else:   # режим остаётся: второй PIN подряд не должен уйти в терминал или ИИ
        send(m.chat.id, f"❌ Неверный PIN. Осталось попыток: {left}. Отправь PIN ещё раз.", kb([[("❌ Отмена", "pin:cancel")]]))


@bot.message_handler(content_types=["document"])
@guarded
def on_document(m):
    uid, cid = m.from_user.id, m.chat.id
    waiting = mode(uid, "input")
    if not waiting or waiting[1] not in ("upload", "deploy", "edit"):
        send(cid, "Файл получил, но не знаю, что с ним делать. Сначала выбери: 📁 Файлы → «Загрузить сюда» "
                  "или 🚀 Деплой → «новая версия».", main_kb())
        return
    if not unlocked(uid):
        require_unlock(send(cid, "🔒"), uid, "")   # после PIN снова ждём этот файл
        return
    doc = m.document
    if doc.file_size and doc.file_size > MAX_FILE:
        send(cid, "❌ Больше 20 МБ — Telegram не даёт ботам скачивать такие файлы. Загрузи через scp.")
        return
    data = bot.download_file(bot.get_file(doc.file_id).file_path)   # при ошибке сети ожидание не сбрасываем
    _, kind, target, _ = waiting
    name = os.path.basename((doc.file_name or "").replace("\\", "/")).strip()
    if name in ("", ".", ".."):
        name = "upload.bin"
    if kind == "deploy":
        if not data.startswith(b"PK"):
            send(cid, "❌ Это не zip-архив. Пришли другой файл.")
            return
        set_mode(uid)
        receive_archive(cid, target, name, data)
        return
    try:
        path = target if kind == "edit" else path_ok(target.rstrip("/") + "/" + name)
    except BadInput:
        send(cid, "❌ Недопустимое имя файла. Переименуй и пришли ещё раз.")
        return
    set_mode(uid)
    receive_file(cid, path, data)


@bot.message_handler(content_types=["photo", "video", "animation", "audio", "voice", "video_note", "sticker"])
@guarded
def on_media(m):
    send(m.chat.id, "Фото, видео и голосовые я не разбираю: Telegram сжимает их и теряет имя файла. "
                    "Чтобы загрузить на сервер, пришли через 📎 → «Файл».")


@bot.message_handler(func=lambda m: True, content_types=["text"])
@guarded
def on_text(m):
    uid, text = m.from_user.id, m.text or ""
    if mode(uid, "pin"):
        handle_pin(m)
    elif like_pin(uid, text.strip()):
        forget(m)
        send(m.chat.id, "🔒 Это похоже на PIN, а я его не спрашивал. Удалил и никуда не передал.\n"
                        "Если это был не PIN, допиши к сообщению ещё слово.", main_kb())
    elif waiting := mode(uid, "input"):
        feed_text(m, waiting)
    elif mode(uid, "term"):
        run_message(m, text, ("term",))
    elif mode(uid, "ai"):
        ask_ai(m.chat.id, uid, text)
    else:
        send(m.chat.id, menu_text(uid), main_kb())
