"""Клиент MCP: запускает сервер srvbot.mcp от имени srvbot-mcp и вызывает его инструменты."""
import json
import logging
import queue
import subprocess
import threading

from .. import mcp as server
from ..config import MCP_CMD

log = logging.getLogger("srvbot")
TIMEOUT = 90   # больше, чем лимит одной команды на сервере


class MCPError(Exception):
    pass


def mode():
    """off, read или full. Файл читаем каждый раз: после «inst.sh mcp» бота не нужно перезапускать."""
    return server.load_conf()["mode"]


class Session:
    """Живёт один вопрос: процесс завершается сам, когда закрывается его ввод."""

    def __init__(self):
        self._n, self._out = 0, queue.Queue()
        try:
            self._p = subprocess.Popen(MCP_CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise MCPError(f"доступ к серверу не запустился: {e.strerror}") from None
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self._ask("initialize", {"protocolVersion": server.PROTOCOLS[0], "capabilities": {},
                                     "clientInfo": {"name": "srvbot", "version": "1"}})
            self._send({"method": "notifications/initialized"})
            self.tools = {t["name"]: t for t in self._ask("tools/list", {})["tools"]}
        except (KeyError, TypeError):
            self.close()
            raise MCPError("доступ к серверу ответил непонятно") from None
        except MCPError:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        try:
            self._p.stdin.close()
        except OSError:
            pass
        threading.Thread(target=self._p.wait, daemon=True).start()   # не ждём и не оставляем зомби

    def _read(self):
        for line in self._p.stdout:
            self._out.put(line)
        self._out.put(None)

    def _send(self, msg):
        try:
            self._p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}).encode() + b"\n")
            self._p.stdin.flush()
        except (OSError, ValueError):
            raise MCPError("доступ к серверу закрылся — проверь: bash inst.sh mcp") from None

    def _ask(self, method, params):
        self._n += 1
        self._send({"id": self._n, "method": method, "params": params})
        try:
            line = self._out.get(timeout=TIMEOUT)
            if line is None:
                raise MCPError("доступ к серверу закрылся — проверь: bash inst.sh mcp")
            m = json.loads(line)
        except queue.Empty:
            raise MCPError("доступ к серверу не ответил вовремя") from None
        except ValueError:
            raise MCPError("доступ к серверу ответил непонятно") from None
        if not isinstance(m, dict) or m.get("id") != self._n or not isinstance(m.get("result"), dict):
            raise MCPError("доступ к серверу вернул ошибку")
        return m["result"]

    def changes(self, name):
        """Меняет ли инструмент сервер. Без явной пометки «только чтение» считаем, что меняет."""
        return self.tools.get(name, {}).get("annotations", {}).get("readOnlyHint") is not True

    def call(self, name, args):
        """→ (текст, ошибка ли это)."""
        if name not in self.tools:
            return "такого инструмента нет", True
        r = self._ask("tools/call", {"name": name, "arguments": args})
        return "\n".join(str(c.get("text", "")) for c in r.get("content", []) if isinstance(c, dict)), bool(r.get("isError"))
