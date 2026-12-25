"""MCP: настоящий сервер отдельным процессом, настоящий клиент и ИИ, который просит инструменты."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from conftest import PIN, ROOT, message, patch_everywhere
from srvbot import mcp
from srvbot.services import ai
from srvbot.services import mcp as client

pytest.importorskip("anthropic")
SERVER = str(ROOT / "src/srvbot/mcp.py")


@pytest.fixture
def host(tmp_path):
    """Папка www открыта, рядом с ней лежит закрытый файл."""
    www = tmp_path / "www"
    www.mkdir()
    (www / "app.conf").write_text("port = 80\npassword = hunter22\nurl = postgres://u:pa55@db/x\n", encoding="utf-8")
    (www / ".env").write_text("TOKEN=1", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("чужое", encoding="utf-8")

    def make(mode="read", logs="0", admin="1"):
        (tmp_path / "mcp.env").write_text(f"MCP_MODE={mode}\nMCP_DIRS={www}\nMCP_LOGS={logs}\n", encoding="utf-8")
        (tmp_path / "policy").write_text(f"ALLOW_ADMIN={admin}\n", encoding="utf-8")
        return mcp.load_conf(tmp_path / "mcp.env", tmp_path / "policy")
    make.dir, make.root = www, tmp_path
    return make


def call(conf, tool, **args):
    r = mcp.Server(conf).call(tool, args)
    return r["content"][0]["text"], r["isError"]


def test_modes(host):
    read = {"host_status", "service_status", "list_dir", "read_file", "search"}
    assert set(mcp.tools_for(host())) == read
    assert set(mcp.tools_for(host(logs="1"))) == read | {"service_logs"}
    assert set(mcp.tools_for(host("full"))) == read | {"write_file", "run_command"}
    assert set(mcp.tools_for(host("full", admin="0"))) == read      # общий рубильник сильнее режима
    assert mcp.tools_for(host("мусор")) == {} and mcp.load_conf(host.root / "нет")["mode"] == "off"


def test_root_and_system_dirs_cannot_be_opened(tmp_path):
    (tmp_path / "c").write_text("MCP_MODE=read\nMCP_DIRS=/ /proc /etc/srvbot relative\n", encoding="utf-8")
    assert mcp.load_conf(tmp_path / "c")["dirs"] == []


def test_reading(host):
    conf = host()
    text, bad = call(conf, "read_file", path=str(host.dir / "app.conf"))
    assert not bad and "port = 80" in text and "hunter22" not in text and "pa55" not in text
    assert "app.conf" in call(conf, "list_dir", path=str(host.dir))[0]
    assert "app.conf:1" in call(conf, "search", path=str(host.dir), text="PORT")[0]
    assert "ничего" in call(conf, "search", path=str(host.dir), text="hunter22")[0]
    assert "Диск" in call(conf, "host_status")[0]


@pytest.mark.parametrize("tool, args, why", [
    ("read_file", {"path": "{root}/outside.txt"}, "вне разрешённых"),
    ("read_file", {"path": "{www}/../outside.txt"}, "вне разрешённых"),
    ("read_file", {"path": "{www}/.env"}, "секреты"),
    ("read_file", {"path": "app.conf"}, "полный путь"),
    ("read_file", {"path": "{www}"}, ""),
    ("read_file", {"path": 5}, "строка"),
    ("read_file", {"path": "{www}/app.conf", "limit": True}, "число"),
    ("read_file", {}, "не хватает"),
    ("read_file", {"path": "{www}/app.conf", "x": 1}, "неизвестные"),
    ("list_dir", {"path": "{root}"}, "вне разрешённых"),
    ("service_status", {"unit": "-x;id"}, "недопустимое"),
])
def test_refusals(host, tool, args, why):
    args = {k: v.format(root=host.root, www=host.dir) if isinstance(v, str) else v for k, v in args.items()}
    text, bad = call(host(), tool, **args)
    assert bad and why in text and "чужое" not in text


def test_symlink_does_not_lead_outside(host):
    try:
        os.symlink(host.root / "outside.txt", host.dir / "link.txt")
    except OSError:
        pytest.skip("нет прав на создание ссылок")
    assert call(host(), "read_file", path=str(host.dir / "link.txt"))[1]
    assert "чужое" not in call(host(), "search", path=str(host.dir), text="чужое")[0]


def test_write_keeps_previous_version(host):
    path = host.dir / "app.conf"
    text, bad = call(host("full"), "write_file", path=str(path), content="port = 81\n")
    assert not bad and path.read_text() == "port = 81\n" and "port = 80" in (host.dir / "app.conf.mcp-bak").read_text()
    assert call(host("full"), "write_file", path=str(host.root / "new.txt"), content="x")[1]


@pytest.mark.skipif(sys.platform == "win32", reason="нужен Linux")
def test_commands(host, monkeypatch):
    assert call(host("full"), "run_command", command="pwd; exit 3") == (f"код возврата 3\n{host.dir}", False)
    monkeypatch.setenv("BOT_TOKEN_X", "секрет")
    assert "секрет" not in call(host("full"), "run_command", command="env")[0]
    monkeypatch.setattr(mcp, "CMD_TIMEOUT", 0.3)
    t = time.monotonic()
    assert call(host("full"), "run_command", command="sleep 30 & sleep 30")[1] and time.monotonic() - t < 5


def test_protocol_survives_garbage(host):
    host()
    lines = ["{broken", "[]", '{"method":"tools/list"}', '{"id":1,"method":"tools/call","params":{"name":"write_file"}}',
             '{"id":2,"method":"nope"}', '{"id":3,"method":"initialize","params":{"protocolVersion":"1999-01-01"}}']
    r = subprocess.run([sys.executable, "-I", SERVER, "--conf", str(host.root / "mcp.env"), "--policy", str(host.root / "policy")],
                       input="\n".join(lines).encode(), capture_output=True, timeout=20)
    out = [json.loads(x) for x in r.stdout.splitlines()]
    assert [o.get("error", {}).get("code") for o in out] == [-32700, -32600, -32602, -32601, None] and not r.stderr
    assert out[-1]["result"]["protocolVersion"] == mcp.PROTOCOLS[0]


# ---- ИИ в боте
@pytest.fixture
def linked(host, monkeypatch):
    """Бот запускает сервер напрямую, без sudo."""
    def use(mode):
        host(mode)
        conf, policy = host.root / "mcp.env", host.root / "policy"
        monkeypatch.setattr(client, "MCP_CMD", [sys.executable, "-I", SERVER, "--conf", str(conf), "--policy", str(policy)])
        monkeypatch.setattr(client, "mode", lambda: mcp.load_conf(conf, policy)["mode"])
    use.dir = host.dir
    return use


@pytest.fixture
def scripted(api, monkeypatch):
    """API отвечает по списку: очередной ответ на каждый запрос."""
    def play(*bodies):
        real, left = ai._create, list(bodies)

        def create(messages, **kw):
            api.body = left.pop(0) if len(left) > 1 else left[0]
            return real(messages, **kw)
        monkeypatch.setattr(ai, "_create", create)
        return api
    return play


def wants(name, **args):
    return message(stop_reason="tool_use", content=[{"type": "tool_use", "id": "t1", "name": name, "input": args}])


def test_ai_reads_host(user, linked, scripted):
    linked("read")
    api = scripted(wants("read_file", path=str(linked.dir / "app.conf")), message("порт 80"))
    assert "читает" in user.press("ai")
    assert "порт 80" in user.say("какой порт?")
    first, second = api.seen[0][2], api.seen[1][2]
    assert "write_file" not in {t["name"] for t in first["tools"]}
    result = second["messages"][-1]["content"][0]
    assert result["tool_use_id"] == "t1" and "port = 80" in result["content"] and "hunter22" not in result["content"]
    assert any("Смотрю" in t for t, _ in user.bot.sent)


def test_ai_cannot_write_in_read_mode(user, linked, scripted):
    linked("read")
    api = scripted(wants("write_file", path=str(linked.dir / "app.conf"), content="x"), message())
    user.say("/ai поменяй")
    assert api.seen[1][2]["messages"][-1]["content"][0]["is_error"] and "80" in (linked.dir / "app.conf").read_text()


@pytest.mark.parametrize("allow", [True, False])
def test_changes_need_approval_and_pin(user, linked, scripted, monkeypatch, allow):
    linked("full")
    path = linked.dir / "app.conf"
    scripted(wants("write_file", path=str(path), content="port = 81"), message("готово"))
    patch_everywhere(monkeypatch, "bg", lambda fn, *a: threading.Thread(target=fn, args=a, daemon=True).start())

    def until(ok):
        end = time.monotonic() + 15
        while not ok():
            assert time.monotonic() < end, user.bot.sent[-1]
            time.sleep(0.02)
    user.say("/ai поменяй порт")
    until(lambda: "Разрешить?" in user.bot.last)
    assert "port = 81" in user.bot.last and "80" in path.read_text()
    if allow:
        assert "PIN" in user.click("Да") and "80" in path.read_text()   # без PIN ничего не происходит
        user.say(PIN)
    else:
        user.click("Нет")
    until(lambda: any("готово" in t for t, _ in user.bot.sent))
    assert ("81" in path.read_text()) is allow


def test_loop_is_limited(user, linked, scripted):
    linked("read")
    api = scripted(*[wants("host_status")] * ai.MAX_ROUNDS, message("хватит"))
    assert "хватит" in user.say("/ai смотри") and len(api.seen) == ai.MAX_ROUNDS + 1
    assert api.seen[-1][2]["tool_choice"] == {"type": "none"}


def test_broken_access_is_explained(user, linked, scripted, monkeypatch):
    linked("read")
    scripted(message())
    for cmd in (["/no/such/program"], [sys.executable, "-c", "pass"], [sys.executable, "-c", "print('мусор')"]):
        monkeypatch.setattr(client, "MCP_CMD", cmd)
        assert "доступ к серверу" in user.say("/ai привет")
    assert "❌" in user.bot.last
