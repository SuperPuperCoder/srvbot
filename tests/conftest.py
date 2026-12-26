"""Тесты не ходят в сеть и ничего не запускают на машине: Telegram и srvctl подменены."""
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import types as pytypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PIN = "135790"
ADMIN = 1001
_salt = bytes(16)
_hash = hashlib.scrypt(PIN.encode(), salt=_salt, n=2 ** 14, r=8, p=1, dklen=32).hex()
for _k in [k for k in os.environ if k.startswith(("AI_", "ANTHROPIC_"))]:
    del os.environ[_k]
os.environ.update({
    "BOT_TOKEN": "123456789:" + "t" * 35, "ADMIN_IDS": str(ADMIN), "TERMINAL_PIN_HASH": f"scrypt:{_salt.hex()}:{_hash}",
    "AI_API_KEY": "test-key-000000", "AI_BASE_URL": "https://ai.test/v1", "STATE_DIRECTORY": tempfile.mkdtemp()})
if not hasattr(os, "getloadavg"):   # Windows
    os.getloadavg = lambda: (0.1, 0.2, 0.3)

import psutil  # noqa: E402
import pytest  # noqa: E402

from srvbot import auth, router, routes, tg  # noqa: E402
from srvbot.services import ai  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
if sys.platform == "win32":
    psutil.users = lambda: []


def check_html(text):
    """Настоящий Telegram отверг бы незакрытые и незнакомые теги."""
    opened = []
    for close, tag in re.findall(r"<(/?)([^<>]*)>", text):
        assert tag in ("b", "code", "pre", "i"), f"тег {tag!r} в {text[:300]!r}"
        if not close:
            opened.append(tag)
        else:
            assert opened and opened.pop() == tag, text[:300]
    assert not opened and "<" not in re.sub(r"</?[a-z]+>", "", text), text[:300]


class FakeBot:
    """Запоминает отправленное и проверяет ограничения Telegram."""

    def __init__(self):
        self.sent = []
        self.files = {}
        self.deleted = []
        self.documents = []

    def _out(self, cid, text, markup, html=True):
        assert text.strip() and len(text) <= 4096
        if html:
            check_html(text)
        assert not markup or sum(map(len, markup.keyboard)) <= 100
        for row in markup.keyboard if markup else []:
            for b in row:
                assert 0 < len(b.callback_data.encode()) <= 64
                router.resolve(b.callback_data)   # каждая показанная кнопка обязана куда-то вести
        self.sent.append((text, markup))
        return pytypes.SimpleNamespace(chat=pytypes.SimpleNamespace(id=cid, type="private"), message_id=len(self.sent))

    def send_message(self, cid, text, reply_markup=None, parse_mode="HTML", **_):
        return self._out(cid, text, reply_markup, parse_mode == "HTML")

    def edit_message_text(self, text, cid, mid, reply_markup=None, **_):
        return self._out(cid, text, reply_markup)

    def get_file(self, file_id):
        return pytypes.SimpleNamespace(file_path=file_id)

    def download_file(self, path):
        return self.files[path]

    def send_document(self, cid, document, caption="", parse_mode="HTML", **_):
        data = document.file.getvalue() if hasattr(document, "file") else document.getvalue()
        assert data and len(caption) <= 1024
        if parse_mode == "HTML":
            check_html(caption)
        self.documents.append((caption, data))
        self.sent.append(("FILE " + caption, None))

    def __getattr__(self, name):
        if name == "delete_message":
            return lambda cid, mid: self.deleted.append(mid)
        if name in ("leave_chat", "answer_callback_query", "send_chat_action"):
            return lambda *a, **k: None
        raise AttributeError(name)

    @property
    def last(self):
        return self.sent[-1][0]

    @property
    def buttons(self):
        """Кнопки последнего сообщения: {текст: данные}."""
        kb = self.sent[-1][1]
        return {b.text: b.callback_data for row in kb.keyboard for b in row} if kb else {}


def patch_everywhere(monkeypatch, name, value):
    """Подменяет имя во всех модулях srvbot, которые его импортировали."""
    for mod, m in list(sys.modules.items()):
        if mod.startswith("srvbot") and hasattr(m, name):
            monkeypatch.setattr(m, name, value)


@pytest.fixture
def bot(monkeypatch):
    fake = FakeBot()
    patch_everywhere(monkeypatch, "bot", fake)
    patch_everywhere(monkeypatch, "bg", lambda fn, *a: fn(*a))
    auth.SESS.clear()
    auth._pending.clear()
    auth.STATE["pin"].clear()
    router._running.clear()
    auth._denied.clear()
    return fake


@pytest.fixture
def calls(monkeypatch):
    """Подменяет все запуски программ. calls.reply[команда] = (код, вывод)."""
    class Calls(list):
        reply = {}
    log = Calls()
    log.reply = {}

    def srvctl(*args, timeout=0, inp=None):
        log.append((*args, inp) if inp is not None else args)
        return log.reply.get(args[0], (0, ""))

    def run(cmd, timeout=0, inp=None):
        log.append(tuple(cmd))
        return log.reply.get(cmd[0], (0, ""))

    def run_raw(args, timeout=0, inp=None):
        log.append((*args, inp) if inp is not None else tuple(args))
        rc, out = log.reply.get(args[0], (0, ""))
        return rc, out.encode(), ""
    for name, fn in (("srvctl", srvctl), ("run", run), ("run_raw", run_raw)):
        patch_everywhere(monkeypatch, name, fn)
    from srvbot.services import caches, release, systemd
    monkeypatch.setattr(release, "latest", lambda: "0.1")   # тесты в сеть не ходят
    monkeypatch.setattr(caches.APT, "val", None)
    monkeypatch.setattr(caches.AUDIT, "val", None)
    for fn in (systemd.units_show, systemd.list_services, systemd.timer_info):
        fn.clear()
    return log


class User:
    """Действия пользователя в чате."""

    def __init__(self, bot, uid=ADMIN):
        self.bot, self.uid = bot, uid

    def _msg(self, **kw):
        return pytypes.SimpleNamespace(
            chat=pytypes.SimpleNamespace(id=self.uid, type="private"), message_id=1,
            from_user=pytypes.SimpleNamespace(id=self.uid, first_name="A<b>", username="u"), **kw)

    def press(self, data):
        m = self._msg()
        router.on_callback(pytypes.SimpleNamespace(id="1", message=m, from_user=m.from_user, data=data))
        return self.bot.last if self.bot.sent else ""

    def click(self, text):
        """Нажать кнопку последнего сообщения по части её текста."""
        return self.press(next(d for t, d in self.bot.buttons.items() if text in t))

    def say(self, text, entities=None):
        """Проводит сообщение через настоящие обработчики telebot в порядке регистрации."""
        self._deliver(self._msg(text=text, content_type="text", entities=entities))
        return self.bot.last if self.bot.sent else ""

    def upload(self, name, data, size=None):
        self.bot.files["f"] = data
        doc = pytypes.SimpleNamespace(file_name=name, file_size=len(data) if size is None else size, file_id="f")
        self._deliver(self._msg(document=doc, text=None, content_type="document"))
        return self.bot.last

    def send_media(self, kind):
        self._deliver(self._msg(text=None, content_type=kind))
        return self.bot.last

    @staticmethod
    def _deliver(m):
        for h in REAL_BOT.message_handlers:
            if REAL_BOT._test_message_handler(h, m):
                h["function"](m)
                return
        raise AssertionError("сообщение никто не обработал")

    def unlock(self):
        self.press("term")
        self.say(PIN)
        auth.set_mode(self.uid)


REAL_BOT = tg.bot
assert routes.__all__   # импорт пакета регистрирует все обработчики


@pytest.fixture
def user(bot, calls):
    return User(bot)


def message(text="ответ", **kw):
    return {"id": "m", "type": "message", "role": "assistant", "model": "x", "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}, "content": [{"type": "text", "text": text}], **kw}


@pytest.fixture
def api(monkeypatch):
    class Api:
        status, body, ctype, seen = 200, message(), "application/json", []
    Api.seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            Api.seen.append((self.path, dict(self.headers), body))
            data = Api.body if isinstance(Api.body, bytes) else json.dumps(Api.body).encode()
            self.send_response(Api.status)
            self.send_header("content-type", Api.ctype)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(ai, "AI_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(ai, "_client", None)
    yield Api
    srv.shutdown()
    srv.server_close()


def pytest_terminal_summary(terminalreporter):
    """На GitHub журнал виден только после входа, поэтому упавшие проверки дублируем заметками на странице запуска."""
    if os.environ.get("GITHUB_ACTIONS"):
        for r in terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []):
            text = str(r.longrepr)[-1200:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            terminalreporter.write_line(f"::error title={r.nodeid.split('[')[0].replace('::', ' ')}::{text}")
