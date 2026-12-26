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


def copies(host, name="app.conf"):
    return sorted(host.dir.glob(f".{name}.mcp-bak-*"))


def call(conf, tool, **args):
    r = mcp.Server(conf).call(tool, args)
    return r["content"][0]["text"], r["isError"]


def test_modes(host):
    read = {"host_status", "service_status", "list_dir", "read_file", "search"}
    assert set(mcp.tools_for(host())) == read
    assert set(mcp.tools_for(host(logs="1"))) == read | {"service_logs"}
    assert set(mcp.tools_for(host("full"))) == read | {"write_file", "edit_file", "run_command"}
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
    assert not bad and path.read_text() == "port = 81\n" and "port = 80" in copies(host)[0].read_text()
    assert call(host("full"), "write_file", path=str(host.root / "new.txt"), content="x")[1]


def test_several_previous_versions_are_kept(host):
    path = host.dir / "app.conf"
    for n in range(8):
        assert not call(host("full"), "write_file", path=str(path), content=f"port = {n}\n")[1]
    assert [c.read_text() for c in copies(host)] == [f"port = {n}\n" for n in range(2, 7)]
    assert not list(host.dir.glob("*.tmp")) and not list(host.dir.glob(".mcp-*"))


@pytest.mark.parametrize("in_place", [False, True])
def test_failed_write_keeps_old_file(host, monkeypatch, in_place):
    path = host.dir / "app.conf"
    before, sync, calls = path.read_bytes(), os.fsync, []

    def broken(fd):   # первая запись — копия, вторая — сам файл: на ней кончается диск
        calls.append(fd)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        sync(fd)
    monkeypatch.setattr(mcp.os, "fsync", broken)
    if in_place:
        monkeypatch.setattr(mcp.Host, "_swap", lambda *a: False)
    text, bad = call(host("full"), "write_file", path=str(path), content="x" * 5000)
    assert bad and "No space" in text and path.read_bytes() == before and not list(host.dir.glob(".mcp-*"))


@pytest.mark.skipif(sys.platform == "win32", reason="нужен Linux")
def test_write_keeps_mode_and_hard_links(host):
    path = host.dir / "app.conf"
    path.chmod(0o604)
    call(host("full"), "write_file", path=str(path), content="1")
    assert path.stat().st_mode & 0o777 == 0o604
    os.link(path, host.dir / "same")
    call(host("full"), "write_file", path=str(path), content="2")
    assert (host.dir / "same").read_text() == "2"


def test_hidden_password_is_never_overwritten(host):
    """ИИ видит [скрыто] вместо пароля и не должен записать это слово в файл."""
    path = host.dir / "app.conf"
    before = path.read_bytes()
    seen = call(host("full"), "read_file", path=str(path))[0].split("\n", 1)[1]
    assert "[скрыто]" in seen
    for tool, args in (("write_file", {"content": seen.replace("80", "81")}),
                       ("edit_file", {"old": "port = 80", "new": "port = 81\npassword = [Скрыт токен]"})):
        text, bad = call(host("full"), tool, path=str(path), **args)
        assert bad and "edit_file" in text and path.read_bytes() == before
    assert call(host("full"), "run_command", command="echo 'password = [скрыто]' > app.conf")[1]
    text, bad = call(host("full"), "edit_file", path=str(path), old="port = 80", new="port = 81")
    assert not bad and path.read_bytes() == before.replace(b"80", b"81") and "hunter22" not in text
    assert copies(host)[0].read_bytes() == before


@pytest.mark.parametrize("line", [
    "Authorization: Bearer hunter22.x", '{"password": "ab\\"hunter22"}', "password = ab;hunter22", "DB_PASS=hunter22", "pwd='a hunter22'",
    "client-secret-v2: hunter22", "AWS_SECRET_ACCESS_KEY=hunter22", "MY_TOKEN=hunter22",
    "mysql --password hunter22", "app --api-key hunter22 --x", "PASS: hunter22", "redis://:hunter22@h/0",
    "postgres://u:p@hunter22@h/x", "<db-password>hunter22</db-password>", "define('DB_PASSWORD', 'hunter22');",
    "CREATE USER a IDENTIFIED BY 'hunter22'",
    "mysqldump -u root -phunter22 db", "curl -s -u bob:hunter22 https://x", "requirepass hunter22", "APP_KEY=hunter22",
    "encryption_key: hunter22", "Cookie: sid=hunter22", "Пароль: hunter22",
    "htpasswd -b /etc/nginx/x bob hunter22", "htpasswd -bc -C 10 f bob hunter22", "htpasswd -nb bob hunter22", "echo hunter22 | passwd --stdin bob",
    "echo 'bob:hunter22' | sudo chpasswd", "echo hunter22 | sudo -S id", "echo hunter22 | docker login -u bob --password-stdin",
    "- name: DB_PASSWORD\n  # общий\n  value: hunter22", "- name: DB_PASSWORD  # общий\n\n  value: hunter22",
    "- value: hunter22  # общий\n  name: DB_PASSWORD", "- name: DB_PASSWORD # a\n  # b\n  value: |\n    hunter22\n",
    "- name: DB_PASSWORD\n  value: hunter22\n", '- name: "API_TOKEN"\n  value: "hunter22"', "- name: DB_PASSWORD\n  value: |\n    hunter22\n",
    '{"name": "DB_PASSWORD", "value": "hunter22"}', '{"value": "hunter22", "name": "DB_PASSWORD"}', "- value: hunter22\n  name: DB_PASSWORD",
    "docker login -u bob -p hunter22 reg.io", "podman login -phunter22", "password hunter22", "  password hunter22;", "creds: hunter22",
    "machine h login bob password hunter22", 'password = """\nhunter22\n"""\nx = 1', "token: '''a\nhunter22'''", "mint_token=hunter22",
    "max_password: hunter22",
    "password:\n  hunter22", "password:   # общий\r\n\r\n  hunter22\r\n", "- db_password:\n    hunter22", '"password":\n  "hunter22"',
    "password: |\n  hunter22", "password: >-\n\n  a\n    b\n  hunter22", "x:\n  token: !!str |2\n      hunter22", "my db password: |\n  hunter22",
    "passwords:\n  - a\n  - hunter22", "passwords:\n- a\n- hunter22", "tokens:\n  # старый\n  - hunter22",
    '"passwords": ["a", "hunter22"]', 'passwords = [\n  "a]",\n  "hunter22",\n]', "tokens: ['a\n hunter22", "tokens: [[1], hunter22]",
    "PIN=hunter22", "DB_PSW=hunter22", "pin: 'a hunter22'", "PIN_HASH=hunter22", "PIN:\n  hunter22",
    "sshpass -p hunter22 ssh x", "sshpass -phunter22 ssh x", "sshpass -v -P word -p 'a hunter22' ssh x",
    "redis-cli -h h -a hunter22", "AUTH hunter22", "127.0.0.1:6379> AUTH user hunter22",
    "https://hooks.slack.com/services/T0/B0/hunter22", "https://discord.com/api/webhooks/1/hunter22"])
def test_secrets_are_hidden(line):
    shown = mcp.hide_secrets(line)
    assert "hunter22" not in shown and "[скрыто]" in shown
    assert mcp.hide_secrets(shown) == shown and shown.count("\n") == line.count("\n")   # номера строк не съезжают


@pytest.mark.parametrize("text", [
    "tokenizer: gpt2", "tokenizer_config = a.json", '"credsStore": "desktop"', "echo привет | tee f", "- name: PORT  # общий\n  value: 80",
    "max_tokens: 4096", "password_min_length: 8", '"maxTokens": 4096,', "token_count=5", "MAX_TOKENS=4096", "token_ttl: 3600",
    "- name: PORT\n  value: 80", '{"name": "PORT", "value": "80"}', "password required pam_unix.so", "password incorrect for bob",
    "PINNED=1", "SPIN=2", "ping=5", "pinned: yes", "pin == 5", "token:\n  ttl: 30\n  name: x", "secrets:\n  - db\n  - web",
    "secrets:\n  - source: db\n    target: x", "tokens: []", "mysql -u root -p shop", "ssh -p 2222 host", "sshpass -e ssh -p 22 host",
    "auth required pam_unix.so", "AUTH failed for user bob from 1.1.1.1", "password:\nport: 80", "password:\n", "  password:\n  port: 80",
    "Забыл пароль и получил ошибку:\n  смотри журнал", "def f(password):\n    return 1", "https://hooks.slack.com/docs"])
def test_ordinary_text_is_not_hidden(text):
    assert mcp.hide_secrets(text) == text


def test_only_the_block_is_hidden():
    text = "db:\n  password: |\n    hunter22\n\n    ещё\n  port: 80\nlist:\n  - password:\n      hunter22\n    user: bob\n"
    assert mcp.hide_secrets(text) == ("db:\n  password: |\n    [скрыто]\n\n    [скрыто]\n  port: 80\nlist:\n  - password:\n      [скрыто]\n"
                                      "    user: bob\n")


def test_hidden_block_cannot_be_revealed_by_edit(host):
    path = host.dir / "a.yml"
    path.write_text("password: |\n  hunter22\nport: 80\n", encoding="utf-8")
    text, bad = call(host("full"), "edit_file", path=str(path), old="password: |", new="note: |")
    assert bad and "виден" in text
    assert not call(host("full"), "edit_file", path=str(path), old="port: 80", new="port: 81")[1]
    assert path.read_text(encoding="utf-8") == "password: |\n  hunter22\nport: 81\n"


@pytest.mark.parametrize("name, closed", [
    ("credentials.html", False), ("secrets.css", False), ("shadow.css", False), ("shadows.scss", False),
    ("secrets.md", True), ("secrets.yml", True), ("secrets.json", True), ("credentials", True), ("credentials.json", True), (".env", True),
    ("id_rsa", True), ("server.key", True), ("shadow", True), ("shadow-", True), ("gshadow", True), ("secrets.yml.bak", True),
    ("credentials.html.bak", True), ("secrets/a.html", True)])
def test_secret_file_names(name, closed):
    assert mcp.is_secret("/srv/" + name) is closed

@pytest.mark.parametrize("name", [".env.bak", ".env~", "config.env.bak-20260101-120000", "config.env.mcp-bak", "server.key.old",
                                  "a.pem.1", "a.key.bak.2", ".htpasswd"])
def test_copies_of_secret_files_are_closed(name):
    assert mcp.is_secret("/srv/" + name) and not mcp.is_secret("/srv/nginx.conf.bak") and not mcp.is_secret("/srv/~")


def test_command_output_and_time_are_limited(host):
    """Бесконечный вывод не съедает память, а процесс в фоне не подвешивает инструмент."""
    h = mcp.Host(host("full"))
    t = time.monotonic()
    text = h._run([sys.executable, "-c", "while True: print('y' * 1000)"])
    assert "остановлена" in text and len(text) < 2 * mcp.MAX_RAW
    child = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'], start_new_session=True)"
    with pytest.raises(mcp.ToolError, match="не завершилось"):
        h._run([sys.executable, "-c", child], timeout=2)
    assert time.monotonic() - t < 15


HUGE = ("a", "a-", "a.", "token", "--", "--token ", "<", "://", "eyJ", "password', '", "a:b@", "curl ", "mysql ", "mysql -", "requirepass ", "password:\n", "password:\n  x\n", "password: |\n",
              "passwords: [", "passwords: [\"", "passwords: ['a', ", "pin=", "_pin", "sshpass -v ", "redis-cli ", "AUTH ", "AUTH\n", ": ", " #:", "\n", "- ",
        "echo ", "htpasswd -b ", "htpasswd -b a ", "name: password #", "name: password\n#\n", "value: a # ", "value: |\n#\n")


@pytest.mark.parametrize("part", range(4))
def test_hiding_secrets_is_fast_on_huge_lines(part):
    for s in HUGE[part::4]:
        t = time.monotonic()
        mcp.hide_secrets(s * (mcp.MAX_FILE // len(s)))
        assert time.monotonic() - t < 15, s


def test_file_that_talks_about_marks_can_be_written(host):
    path = host.dir / "doc.txt"
    path.write_text("метка [скрыто] в описании\n", encoding="utf-8")
    assert not call(host("full"), "write_file", path=str(path), content="новое: [скрыто]\n")[1]


def test_edit_file(host):
    path = host.dir / "a.txt"
    path.write_bytes("раз\r\nдва\r\nдва\r\nsecret = qwerty99\r\n".encode())

    def edit(old, new="x", p=path):
        return call(host("full"), "edit_file", path=str(p), old=old, new=new)
    assert "несколько раз" in edit("два")[0]
    # угаданный и неугаданный пароль дают одинаковый ответ
    assert edit("qwerty99") == edit("qwerty00") and edit("secret = qwe")[1] and edit("")[1]
    assert not edit("раз\nдва", "три\nчетыре")[1]
    assert path.read_bytes() == "три\r\nчетыре\r\nдва\r\nsecret = qwerty99\r\n".encode()
    assert "стал бы виден" in edit("secret = ", "note ")[0] and "стал бы виден" in edit("secret = ", "token = 1\nnote ")[0]
    assert not edit("secret = ", "password = ")[1] and "qwerty99" in path.read_text(encoding="utf-8")
    assert "вне разрешённых" in edit("чужое", p=host.root / "outside.txt")[0]
    assert "секреты" in edit("TOKEN", p=host.dir / ".env")[0]
    path.write_bytes(b"\xff\xfe abc")
    assert "UTF-8" in edit("abc")[0]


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


def test_edit_is_shown_completely(user, linked, scripted, monkeypatch):
    linked("full")
    scripted(wants("edit_file", path=str(linked.dir / "app.conf"), old="port = 80", new="port = 81"), message("готово"))
    monkeypatch.setattr("srvbot.routes.ai.APPROVE_WAIT", 0)   # никто не нажал — значит нет
    user.say("/ai поменяй порт")
    asked = next(t for t, _ in user.bot.sent if "Разрешить?" in t)
    assert "изменить файл" in asked and "port = 80" in asked and "port = 81" in asked
    assert "80" in (linked.dir / "app.conf").read_text()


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
