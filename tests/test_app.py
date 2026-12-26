"""Настоящий запуск `python -m srvbot` отдельным процессом. Вместо Telegram — локальный сервер."""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from conftest import ROOT

START = """
import os, sys, telebot
telebot.apihelper.API_URL = os.environ["FAKE_API"] + "/bot{0}/{1}"
import srvbot.app
srvbot.app.READY_AFTER = 0
from srvbot.app import main
main()
"""


def test_bot_starts_polls_and_answers(tmp_path):
    seen, updates = [], []
    msg = {"message_id": 1, "date": 1, "chat": {"id": 1001, "type": "private"}}
    updates.append([{"update_id": 1, "message": {**msg, "from": {"id": 1001, "is_bot": False, "first_name": "A"}, "text": "/menu",
                                                 "entities": [{"type": "bot_command", "offset": 0, "length": 5}]}}])

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            method = self.path.rsplit("/", 1)[-1].split("?")[0]
            body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode("utf-8", "replace")
            seen.append((method, parse_qs(self.path.partition("?")[2] + "&" + body).get("text", [""])[0]))
            result = True
            if method == "getMe":
                result = {"id": 1, "is_bot": True, "first_name": "b", "username": "b"}
            elif method == "getUpdates":
                skipping = "offset=-1" in self.path + body
                result = [] if skipping or not updates else updates.pop()
                time.sleep(0.05)
            elif method == "sendMessage":
                result = msg
            data = json.dumps({"ok": True, "result": result}).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True).start()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "TG_IPV6": "on", "STATE_DIRECTORY": str(tmp_path), "INVOCATION_ID": "run-7",
           "FAKE_API": f"http://127.0.0.1:{srv.server_port}"}
    log = open(tmp_path / "log", "w+", encoding="utf-8")
    p = subprocess.Popen([sys.executable, "-c", START], env=env, stdout=log, stderr=log)
    try:
        end = time.time() + 30
        while time.time() < end and p.poll() is None and not (any("Выбери раздел" in t for _, t in seen)
                                                                   and (tmp_path / "ready").exists()):
            time.sleep(0.05)
        alive = p.poll() is None
    finally:
        p.kill()
        p.wait()
        srv.shutdown()
        log.seek(0)
        out = log.read()
        log.close()
    texts = [t for _, t in seen]
    assert alive, out
    assert any("srvbot" in t or "Сервер загрузился" in t for t in texts), (seen, out)
    assert any("Выбери раздел" in t for t in texts), (seen, out)
    assert (tmp_path / "ready").read_text() == "run-7", out   # этой отметки ждёт установщик
    assert os.environ["BOT_TOKEN"] not in out


def test_missing_token_is_explained():
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "BOT_TOKEN": ""}
    r = subprocess.run([sys.executable, "-m", "srvbot"], env=env, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1 and "BOT_TOKEN не задан" in r.stderr and "Traceback" not in r.stderr
