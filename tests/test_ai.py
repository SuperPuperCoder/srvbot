"""Клиент проверяется на настоящем SDK и локальном HTTP-сервере вместо API."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import ADMIN
from srvbot import auth
from srvbot.services import ai

pytest.importorskip("anthropic")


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


def test_request_format(api):
    assert ai.ask([{"role": "user", "content": "привет"}]) == "ответ"
    path, headers, body = api.seen[0]
    headers = {k.lower(): v for k, v in headers.items()}
    assert path == "/v1/messages"
    assert headers["x-api-key"] == "test-key-000000" and headers["authorization"] == "Bearer test-key-000000"
    assert body["model"] == "claude-sonnet-5-5" and body["messages"] == [{"role": "user", "content": "привет"}]


@pytest.mark.parametrize("status, body, ctype, want", [
    (401, {"type": "error", "error": {"type": "x", "message": "Invalid API key."}}, "application/json", "не принял ключ"),
    (404, {"error": {"message": "no"}}, "application/json", "не знает модель"),
    (400, {"error": {"message": "bad test-key-000000"}}, "application/json", "ошибку 400"),
    (200, b"<html>hi</html>", "text/html", ""),
    (200, b"{broken", "application/json", ""),
    (200, {"hello": 1}, "application/json", "формате"),
    (200, {"choices": []}, "application/json", "формате"),
    (200, message(content=[]), "application/json", "пустой"),
    (200, message(content=[{"type": "text", "text": None}]), "application/json", "пустой"),
    (200, message(stop_reason="refusal"), "application/json", "отказалась"),
])
def test_bad_answers_become_clear_errors(api, status, body, ctype, want):
    api.status, api.body, api.ctype = status, body, ctype
    with pytest.raises(ai.AIError) as e:
        ai.ask([{"role": "user", "content": "x"}])
    assert want in str(e.value) and "test-key" not in str(e.value)


def test_history_is_trimmed():
    h = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)} for i in range(101)]
    out = ai.trim(h)
    assert len(out) <= ai.HIST_MESSAGES and out[0]["role"] == "user" and out[-1]["content"] == "100"
    big = [{"role": "user", "content": "x" * (ai.HIST_CHARS + 1)}]
    assert ai.trim(big) == big


def test_chat(user, api):
    user.press("ai")
    api.body = message("<b>& длинный\n" * 700)
    user.say("вопрос 1")
    assert "&lt;b&gt;" in user.bot.last
    api.body = message()
    user.say("вопрос 2")
    assert [m["role"] for m in api.seen[1][2]["messages"]] == ["user", "assistant", "user"]
    api.status = 401
    assert "ключ" in user.say("вопрос 3")
    s = auth.sess(ADMIN)
    assert not s["ai_busy"] and len(s["ai_hist"]) == 4   # неудачный вопрос в историю не попал
    user.press("ai:new")
    assert s["ai_hist"] == []
    user.say("/exit")
    assert not s["ai"]


def test_not_configured(user, monkeypatch):
    monkeypatch.setattr(ai, "AI_KEY", "")
    assert "🧠 ИИ" not in user.press("menu") and not any("ИИ" in b for b in user.bot.buttons)
    assert "не настроен" in user.press("ai")
    assert "не настроен" in user.say("/ai привет")
