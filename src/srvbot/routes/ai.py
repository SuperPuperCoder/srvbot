"""Чат с нейросетью. В API уходит только то, что написал сам пользователь: данные сервера не передаются."""
from urllib.parse import urlsplit

from ..auth import sess
from ..config import AI_MODEL, AI_URL
from ..router import command, route
from ..services import ai
from ..text import chunks, esc
from ..tg import BACK, bg, bot, kb, safe, send, show

ROWS = [[("🆕 Новый диалог", "ai:new"), ("🚪 Выйти", "ai:off")], [BACK]]
SETUP = ("🧠 <b>ИИ не настроен</b>\nЗапусти на сервере <code>bash inst.sh ai</code> — он спросит адрес API, "
         "ключ и модель.")


def intro(uid):
    n = len(sess(uid)["ai_hist"]) // 2
    return (f"🧠 <b>ИИ</b> · <code>{esc(AI_MODEL)}</code>\nAPI: {esc(urlsplit(AI_URL).netloc)}\n\n"
            "Пиши вопрос обычным сообщением, я помню разговор"
            + (f" (вопросов в памяти: {n})" if n else "") + ".\n"
            "⚠️ Сообщения уходят на этот API: не присылай пароли и ключи.\n/exit — выйти.")


@route("ai")
def ai_chat(ctx):
    if not ai.enabled():
        ctx.show(SETUP, [[BACK]])
        return
    s = sess(ctx.uid)
    s["ai"], s["term"] = True, False
    ctx.show(intro(ctx.uid), ROWS)


@route("ai:new")
def ai_new(ctx):
    sess(ctx.uid)["ai_hist"] = []
    ai_chat(ctx)


@route("ai:off")
def ai_off(ctx):
    sess(ctx.uid)["ai"] = False
    ctx.show("🧠 Чат с ИИ закрыт.", [[BACK]])


@command("ai")
def c_ai(m):
    uid, question = m.from_user.id, (m.text or "").partition(" ")[2].strip()
    if not ai.enabled():
        send(m.chat.id, SETUP, kb([[BACK]]))
    elif question:
        ask_ai(m.chat.id, uid, question)
    else:
        s = sess(uid)
        s["ai"], s["term"] = True, False
        send(m.chat.id, intro(uid), kb(ROWS))


def ask_ai(cid, uid, question):
    s = sess(uid)
    if not question.strip():
        return
    if s["ai_busy"]:
        send(cid, "⏳ Ещё отвечаю на предыдущий вопрос.")
        return
    s["ai_busy"] = True
    try:
        m = send(cid, "🧠 Думаю…")
        safe(bot.send_chat_action, cid, "typing")
        bg(_answer, m, uid, question)
    except Exception:
        s["ai_busy"] = False
        raise


def _answer(m, uid, question):
    s = sess(uid)
    hist = s["ai_hist"]
    try:
        asked = hist + [{"role": "user", "content": question}]
        answer = ai.ask(asked)
        if s["ai_hist"] is hist:   # пока ждали ответ, могли нажать «Новый диалог»
            s["ai_hist"] = ai.trim(asked + [{"role": "assistant", "content": answer}])
        first, *rest = chunks(answer)
        show(m, esc(first), None if rest else kb(ROWS))
        for i, part in enumerate(rest):
            send(m.chat.id, esc(part), kb(ROWS) if i == len(rest) - 1 else None)
    except ai.AIError as e:
        show(m, "❌ " + esc(str(e)), kb(ROWS))
    finally:
        s["ai_busy"] = False
