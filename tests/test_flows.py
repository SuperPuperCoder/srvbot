"""Сценарии целиком: нажатия и сообщения проходят тот же путь, что и в жизни."""
import time

import pytest

from conftest import ADMIN, PIN, User
from srvbot import auth, config, router, state
from srvbot.routes import deploy, terminal
from srvbot.tg import rk


def simple_routes():
    return [k for k, r in router.ROUTES.items() if all(hasattr(s, "default") for s in r.specs)]


@pytest.mark.parametrize("garbage", ["", "мусор | x\t\n== \n[ 1] \ta\tb\tc\td\te\tf\tg", "a|b|c|d|e|f|g\n1\t/x\n-- cursor:"])
def test_every_screen_survives_garbage_output(user, calls, monkeypatch, garbage):
    """Любой экран обязан пережить пустой и бессмысленный вывод системных программ."""
    monkeypatch.setattr("srvbot.routes.tools.tool_speed", lambda: "ok")
    monkeypatch.setattr("srvbot.routes.tools.tool_myip", lambda: "ok")
    user.unlock()
    calls.reply = dict.fromkeys(
        ["systemctl", "journalctl", "apt", "audit", "ports", "conns", "f2b", "ls", "dps", "cleaninfo", "ufwlist", "ufw",
         "dstats", "ddf", "updlog", "backups", "schedule", "stat", "head", "get", "du", "dinfo", "dlogs"], (0, garbage))
    k = rk("/some/name")
    with_args = ["mon:1", "mon:24", "ps:cpu", "ps:mem", "p:1", "svl:run:0", "svl:fail:9", "svl:all:0", f"su:{k}", f"lg:{k}",
                 f"fd:{k}:5", f"ff:{k}", f"fv:{k}", f"fg:{k}", f"fs:{k}", f"fe:{k}", f"fr:{k}", f"fu:{k}", f"dc:{k}",
                 f"dl:{k}", f"da:rm:{k}", "cl:apt", "tl:ping", "sch:m:daily", "sch:t:06:00", "sch:r:08:00", "sch:n:n_ssh",
                 f"ask:svca:stop:{k}", "ask:kill:1:TERM"]
    for data in simple_routes() + with_args:
        if data != "term:off":
            text = user.press(data)
            assert not text.startswith(("❌ Ошибка", "⌛")), (data, text)
    for c in ("/start", "/status", "/report", "/ps py", "/security", "/unban x", "/unban 1.2.3.4", "/exit", "/ai", "/lock"):
        assert not user.say(c).startswith("❌ Ошибка"), c


def test_stranger_gets_nothing(bot, calls):
    stranger = User(bot, 666)
    stranger.press("ask:reboot")
    stranger.say("/sh id")
    assert calls == []
    assert len(bot.sent) == 1 and "Чужой" in bot.last   # одно уведомление админу


def test_dangerous_routes_require_pin():
    """Список менять осознанно: всё, что даёт root, обязано быть под PIN."""
    must = {"files", "fd", "ff", "fv", "fg", "fe", "fr", "fu", "fgo", "term", "tq", "ask:kill", "ask:svca", "da", "dock:prune",
            "dpu", "dpr", "fw:allow", "fw:deny", "fw:only", "fw:ban", "fw:del", "fwd", "ai:ok"}
    assert {k for k, r in router.ROUTES.items() if r.pin} == must
    assert {k for k, a in router.ACTIONS.items() if not a.pin} == {"svc", "clean", "update", "reboot"}
    assert {k for k, i in router.INPUTS.items() if not i.pin} == {"tool"}


def test_pin_opens_original_screen_and_blocks_after_three_errors(user, calls, monkeypatch):
    calls.reply["ls"] = (0, "f\t10\t2026-01-01 10:00\t644\troot\ta.txt")
    assert "Нужен PIN" in user.press("files")
    assert "/root" in user.say(PIN) and any("a.txt" in b for b in user.bot.buttons)
    user.press("term:off")
    for _ in range(3):
        user.press("term")
        user.say("000000")
    assert "Трижды" in user.bot.last
    assert "Слишком много" in user.press("term")
    # перезапуск бота: сессии пропали, блокировка прочитана с диска
    auth.SESS.clear()
    monkeypatch.setattr(auth, "STATE", state._load_state())
    assert "Слишком много" in user.press("term") and auth.pin_blocked(ADMIN) > 800
    now = time.time()
    monkeypatch.setattr(auth.time, "time", lambda: now + 901)
    assert "Нужен PIN" in user.press("term")
    user.say(PIN)
    assert auth.STATE["pin"] == {}


def test_confirmation_works_once(user, calls):
    user.press("ask:reboot")
    yes = user.bot.buttons["✅ Да"]
    user.press(yes)
    user.press(yes)
    assert calls.count(("reboot",)) == 1 and "устарела" in user.bot.last


def test_confirmed_action_needs_live_session(user, calls):
    user.unlock()
    user.press("ask:svca:stop:" + rk("nginx"))
    auth.sess(ADMIN)["until"] = 0
    assert "Доступ истёк" in user.click("Да")
    assert not any("svcany" in c for c in calls)


def test_firewall_input_retries_until_valid(user, calls):
    user.unlock()
    user.press("fw:allow")
    assert "порт" in user.say("99999")
    assert "8443" in user.say("8443/tcp 1.2.3.4")
    user.click("Да")
    assert ("ufwadd", "allow", "tcp", "8443", "1.2.3.4/32") in calls


def test_restrict_port_needs_port_without_panel(user, calls, monkeypatch):
    user.unlock()
    user.press("fw:only")
    assert "порт и IP" in user.say("1.2.3.4")
    user.say("8443 1.2.3.4")
    user.click("Да")
    assert ("ufwrestrict", "8443", "1.2.3.4/32") in calls
    monkeypatch.setattr("srvbot.routes.firewall.PANEL_PORT", "9000")
    user.press("fw:only")
    assert "9000" in user.say("1.2.3.4")


def test_ban_whole_internet_is_refused(user, calls):
    user.unlock()
    user.press("fw:ban")
    assert "весь интернет" in user.say("0.0.0.0/0")


def test_file_upload(user, calls):
    user.unlock()
    user.press("fu:" + rk("/opt"))
    assert "Жду файл" in user.say("текст вместо файла")
    assert "20 МБ" in user.upload("big", b"x", size=30_000_000)
    assert "/opt/evil.sh" in user.upload("../../etc/evil.sh", b"data")
    user.click("Да")
    assert ("put", "/opt/evil.sh", b"data") in calls


def test_edit_keeps_whitespace(user, calls):
    user.unlock()
    user.press("fe:" + rk("/a.yml"))
    user.say("  key: 1")
    user.click("Да")
    assert ("put", "/a.yml", b"  key: 1\n") in calls


def test_deploy_flow(user, calls, monkeypatch):
    monkeypatch.setitem(config.DEPLOY, "demo", "Demo")
    monkeypatch.setitem(config.BOTS, "demo", {"title": "Demo", "units": ["demo-bot"]})
    calls.reply["deploy"] = (0, "шаг\nRESULT rolledback")
    user.unlock()
    ctx = router.Ctx(user._msg(), ADMIN, "dpu:demo")
    deploy.new_version(ctx, "demo")
    assert "не zip" in user.upload("a.txt", b"hello")
    assert "Demo" in user.upload("a.zip", b"PK..")
    assert "откатил назад" in user.click("Да")


def test_docker_cleanup_needs_pin(user, calls):
    """Она удаляет остановленные контейнеры, поэтому обычной чисткой быть не может."""
    calls.reply["cleaninfo"] = (0, "apt|1\ndocker|Images: 1GB")
    user.press("maint")
    assert "PIN" in user.click("Мусор Docker") and ("clean", "docker") not in calls


@pytest.mark.parametrize("cmd", [
    "rm -rf /", "rm -rf /var/lib", "rm -rf /etc/nginx", "rm -r -f x", "rm x -fr", "rm --recursive x", "/bin/rm -R x", "cd / && rm -rf *",
    "find / -delete", "find /var -name x -exec rm {} +", "find . | xargs -0 rm", "mv /etc /tmp/x", "echo x > /etc/passwd", "chmod -R 777 /srv",
    "sudo reboot", "ufw --force reset", "systemctl stop --now ssh.service", "docker volume rm db", "dd if=/dev/zero of=/dev/sda"])
def test_dangerous_commands_are_asked(cmd):
    assert terminal.DANGER.search(cmd)


@pytest.mark.parametrize("cmd", [
    "rm x.txt", "rm -f /tmp/x.log", "docker run --rm -v /a:/a img", "find / -name rm", "ls -lR /etc", "grep -r rm /etc", "cat /etc/passwd",
    "cp -r /etc/nginx /root/", "systemctl restart nginx", "last reboot", "rm x; ls -r", "echo 1 > /tmp/x", "chmod 644 /etc/hosts"])
def test_usual_commands_are_not_asked(cmd):
    assert not terminal.DANGER.search(cmd)


def test_danger_check_is_fast():
    t = time.monotonic()
    for s in ("rm ", "rm -", "find ", "mv /", "chmod -", "dd ", " -", "xargs "):
        terminal.DANGER.search(s * (8000 // len(s)))
    assert time.monotonic() - t < 10


def test_terminal(user, calls, monkeypatch):
    class Now:   # поток выполняется сразу
        def __init__(self, target, args, daemon):
            self.go = lambda: target(*args)

        def start(self):
            self.go()
    monkeypatch.setattr(terminal.threading, "Thread", Now)
    calls.reply["exec"] = (0, "привет\n__SRVBOT__ 0 /tmp")
    user.press("term")
    user.say(PIN)
    assert "привет" in user.say("echo привет")
    assert auth.sess(ADMIN)["cwd"] == "/tmp" and not auth.sess(ADMIN)["busy"]
    assert "Опасная команда" in user.say("rm -rf /")
    assert "интерактивная" in user.say("nano x")
    assert not any("rm -rf /" in str(c) for c in calls)
