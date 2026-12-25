"""Чат с нейросетью. Если владелец включил MCP, ИИ сам смотрит сервер, а изменения делает только после кнопки «✅ Да»."""
import secrets
import threading
from urllib.parse import urlsplit

from ..auth import sess
from ..config import AI_MODEL, AI_URL
from ..router import command, route
from ..services import ai, mcp
from ..text import chunks, esc, visible
from ..tg import BACK, bg, bot, kb, safe, send, show
from ..validators import BadInput

ROWS = [[("🆕 Новый диалог", "ai:new"), ("🚪 Выйти", "ai:off")], [BACK]]
SETUP = ("🧠 <b>ИИ не настроен</b>\nЗапусти на сервере <code>bash inst.sh ai</code> — он спросит адрес API, "
         "ключ и модель.")
ACCESS = {
    "off": "🔌 Доступа к серверу у ИИ нет. Включить: <code>bash inst.sh mcp</code>",
    "read": "👁 ИИ читает разрешённые папки и состояние сервера, менять ничего не может",
    "full": "✍️ ИИ читает сервер, пишет файлы и запускает команды без root — каждое изменение после твоего «Да» и PIN"}
APPROVE_WAIT = 180
_approvals = {}


def intro(uid):
    n, mode = len(sess(uid)["ai_hist"]) // 2, mcp.mode()
    return (f"🧠 <b>ИИ</b> · <code>{esc(AI_MODEL)}</code>\nAPI: {esc(urlsplit(AI_URL).netloc)}\n\n"
            "Пиши вопрос обычным сообщением, я помню разговор"
            + (f" (вопросов в памяти: {n})" if n else "") + ".\n"
            f"{ACCESS[mode]}\n"
            "⚠️ На этот API уходят твои сообщения" + ("" if mode == "off" else " и всё, что ИИ прочитает на сервере")
            + ": не присылай пароли и ключи.\n/exit — выйти.")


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


def _what(name, args):
    return f"{name} " + str(args.get("command") or args.get("path") or args.get("unit") or "")


def ask_approval(cid, name, args):
    """Показывает, что именно ИИ хочет сделать, и ждёт кнопку. Нет ответа — значит нет."""
    n, item = secrets.token_hex(6), {"done": threading.Event(), "ok": False}
    _approvals[n] = item
    rows = [[("✅ Да", f"ai:ok:{n}"), ("❌ Нет", f"ai:no:{n}")]]
    if name == "run_command":
        title, body = "выполнить команду", [args.get("command", "")]
    elif name == "edit_file":
        title = "изменить файл"
        body = [args.get("path", ""), "", "➖ было:", args.get("old", ""), "", "➕ станет:", args.get("new", "")]
    else:
        title, body = "записать файл", [args.get("path", ""), args.get("content", "")]
    try:
        text = visible("\n".join(map(str, body))) or "(пусто)"
        # целиком: обрезанный хвост нельзя было бы проверить; &, < и кавычки в HTML длиннее, для них режем мельче
        parts = chunks(text, 3000 if len(esc(text)) < len(text) * 1.2 else 600)
        if len(parts) > 6 or any(len(esc(p)) > 3800 for p in parts):
            send(cid, "⚠️ ИИ хотел записать слишком большой файл, я отказал: проверить его в чате нельзя.")
            return False
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            send(cid, (f"✋ <b>ИИ хочет {title}</b>\n" if i == 0 else "")
                 + f"<pre>{esc(part)}</pre>" + ("\nРазрешить?" if last else ""), kb(rows) if last else None)
        item["done"].wait(APPROVE_WAIT)
        return item["ok"]
    finally:
        _approvals.pop(n, None)


def _decide(n, ok):
    item = _approvals.pop(n, None)
    if item is None:
        raise BadInput("Запрос ИИ уже не ждёт ответа.")
    item["ok"] = ok
    item["done"].set()


@route("ai:ok", str, pin=True)
def approve(ctx, n):
    _decide(n, True)
    ctx.show("✅ Разрешено, выполняю.")


@route("ai:no", str)
def refuse(ctx, n):
    _decide(n, False)
    ctx.show("❌ Отказано, ИИ это не сделает.")


def _ask_with_host(m, asked):
    if mcp.mode() == "off":
        return ai.ask(asked)
    seen = []

    def on_tool(name, args):
        seen.append(_what(name, args))
        safe(show, m, "🔎 Смотрю: <code>" + esc(seen[-1][:300]) + "</code>")
    try:
        with mcp.Session() as host:
            return ai.ask(asked, host, lambda name, args: ask_approval(m.chat.id, name, args), on_tool)
    except mcp.MCPError as e:
        raise ai.AIError(str(e)) from None


def _answer(m, uid, question):
    s = sess(uid)
    hist = s["ai_hist"]
    try:
        asked = hist + [{"role": "user", "content": question}]
        answer = _ask_with_host(m, asked)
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
