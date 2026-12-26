"""Сценарии целиком: нажатия и сообщения проходят тот же путь, что и в жизни."""
import time
from types import SimpleNamespace

import pytest

from conftest import ADMIN, PIN, User
from srvbot import auth, config, router, state
from srvbot.routes import deploy, services, terminal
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
    must = {"files", "fd", "ff", "fv", "fg", "fe", "fr", "fu", "fgo", "term", "tq", "ask:kill", "ask:svca", "da", "dl", "dock:prune",
            "self:go", "dpu", "dpr", "fw:allow", "fw:deny", "fw:only", "fw:ban", "fw:del", "fwd", "ai:ok"}
    assert {k for k, r in router.ROUTES.items() if r.pin} == must
    assert {k for k, a in router.ACTIONS.items() if not a.pin} == {"svc", "clean", "update", "reboot"}
    assert {k for k, i in router.INPUTS.items() if not i.pin} == {"tool"}


def test_pin_opens_original_screen_and_blocks_after_three_errors(user, calls, monkeypatch):
    calls.reply["ls"] = (0, "f\t10\t2026-01-01 10:00\t644\troot\ta.txt")
    assert "Нужен PIN" in user.press("files")
    assert "/root" in user.say(PIN) and any("a.txt" in b for b in user.bot.buttons)
    user.press("term:off")
    user.press("term")
    for _ in range(3):   # подряд, без новых нажатий: второй PIN не должен уйти в терминал или ИИ
        user.say("000000")
    assert len(user.bot.deleted) == 4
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


@pytest.mark.parametrize("net", ["0.0.0.0/0", "0.0.0.0/1", "::/0", "2000::/3"])
def test_ban_whole_internet_is_refused(user, calls, net):
    user.unlock()
    user.press("fw:ban")
    assert "слишком большая" in user.say(net)


def test_file_upload(user, calls):
    user.unlock()
    user.press("fu:" + rk("/opt"))
    assert "Жду файл" in user.say("текст вместо файла")
    assert "20 МБ" in user.upload("big", b"x", size=30_000_000)
    assert "/opt/evil.sh" in user.upload("../../etc/evil.sh", b"data")
    user.click("Да")
    assert ("put", "/opt/evil.sh", "4", b"data") in calls


def test_edit_keeps_whitespace(user, calls):
    user.unlock()
    user.press("fe:" + rk("/a.yml"))
    user.say("  key: 1")
    user.click("Да")
    assert ("put", "/a.yml", "9", b"  key: 1\n") in calls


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
    "systemctl reboot", "systemctl --force poweroff", "/sbin/reboot", "sudo /usr/sbin/shutdown now", "iptables --flush",
    "iptables -t nat -F", "sudo reboot", "ufw --force reset", "systemctl stop --now ssh.service", "docker volume rm db", "dd if=/dev/zero of=/dev/sda"])
def test_dangerous_commands_are_asked(cmd):
    assert terminal.DANGER.search(cmd)


@pytest.mark.parametrize("cmd", [
    "rm x.txt", "rm -f /tmp/x.log", "docker run --rm -v /a:/a img", "find / -name rm", "ls -lR /etc", "grep -r rm /etc", "cat /etc/passwd",
    "cp -r /etc/nginx /root/", "systemctl restart nginx", "systemctl status reboot.target", "iptables -L -n", "last reboot", "rm x; ls -r", "echo 1 > /tmp/x", "chmod 644 /etc/hosts"])
def test_usual_commands_are_not_asked(cmd):
    assert not terminal.DANGER.search(cmd)


def test_danger_check_is_fast():
    t = time.monotonic()
    for s in ("rm ", "rm -", "find ", "mv /", "chmod -", "dd ", " -", "xargs ", "iptables ", "systemctl -a ", "/"):
        terminal.DANGER.search(s * (8000 // len(s)))
    assert time.monotonic() - t < 10


MENU = ["menu", "st", "fw", "sv", "upd", "pin:cancel"]


@pytest.fixture
def executed(calls, monkeypatch):
    """Команды, которые дошли до запуска."""
    done = []
    monkeypatch.setattr(terminal, "run_cmd", lambda cid, uid, cmd, confirmed=False: done.append(cmd))
    return done


@pytest.mark.parametrize("leave", MENU + ["/menu", "/status", "/exit"])
def test_leaving_terminal_closes_it(user, executed, leave):
    user.unlock()
    user.press("term")
    user.say("id")
    (user.say if leave[0] == "/" else user.press)(leave)
    user.say("reboot")
    assert executed == ["id"] and auth.mode(ADMIN) is None


def test_quick_buttons_stay_in_terminal(user, executed):
    user.unlock()
    user.press("term")
    user.press("tq:uptime")
    user.say("id")
    assert executed == ["uptime", "id"]


def test_cancelled_danger_returns_to_terminal(user, calls):
    user.unlock()
    user.press("term")
    user.say("rm -rf /x")
    assert "Терминал" in user.click("Отмена") and auth.mode(ADMIN, "term")


def test_only_one_mode_at_a_time(user, executed, monkeypatch):
    asked = []
    monkeypatch.setattr("srvbot.routes.messages.ask_ai", lambda cid, uid, q: asked.append(q))
    user.unlock()
    user.press("term")
    user.press("ai")
    user.say("вопрос")
    user.press("fw:ban")
    assert "заблокировать" in user.say("1.2.3.4").lower()
    user.say("после ввода")
    assert asked == ["вопрос"] and executed == []


def test_pin_returns_to_ai_chat(user, calls):
    user.press("ai")
    user.press("ai:ok:x")
    assert auth.mode(ADMIN, "pin")
    user.say(PIN)
    assert auth.mode(ADMIN, "ai")


@pytest.mark.parametrize("where", [None, "ai"])
def test_stray_pin_is_deleted_and_goes_nowhere(user, monkeypatch, where):
    asked = []
    monkeypatch.setattr("srvbot.routes.messages.ask_ai", lambda cid, uid, q: asked.append(q))
    user.press("term")
    user.press(where or "menu")
    assert "похоже на PIN" in user.say(PIN)
    assert "похоже на PIN" in user.say("Qwerty!9")   # PIN бывает и не из цифр, после запроса ждём и такой
    assert len(user.bot.deleted) == 2 and asked == [] and auth.STATE["pin"] == {}
    for word in ("спасибо", "как дела на сервере", "Обновление!"):
        user.say(word)
    assert len(user.bot.deleted) == 2


def test_undeleted_pin_is_reported(user, monkeypatch):
    def broken(*a):
        raise RuntimeError("нет прав")
    monkeypatch.setattr(user.bot, "delete_message", broken, raising=False)
    user.press("term")
    user.say(PIN)
    assert any("Удали его сам" in t for t, _ in user.bot.sent)


def test_file_is_awaited_after_pin(user, calls):
    user.unlock()
    user.press("fu:" + rk("/opt"))
    auth.sess(ADMIN)["until"] = 0
    assert "Нужен PIN" in user.upload("a.txt", b"x")
    assert "повтори" in user.say(PIN)
    assert "/opt/a.txt" in user.upload("a.txt", b"x")


def ent(kind, offset, length):
    return SimpleNamespace(type=kind, offset=offset, length=length)


def test_command_changed_by_telegram_is_not_run(user, executed):
    user.unlock()
    user.press("term")
    assert "оформление" in user.say("a  b  c", [ent("spoiler", 2, 1)])      # было: a || b || c
    assert "оформление" in user.say("echo date", [ent("code", 5, 4)])       # было: echo `date`
    user.say("echo 📁", [ent("pre", 0, 7)])                                 # вставлено целиком моноширинным
    assert executed == ["echo 📁"]
    for size in (2048, 2775, 4096):   # Telegram Desktop режет по пустой строке где-то от 2048 до 4096
        user.press("term")
        user.say("x" * size)
        user.say("хвост")
        user.say("/sh " + "x" * size)
    user.say("/sh " + "x" * 2045)     # всего 2049: Telegram считает и сам «/sh »
    user.say("/sh " + "📁" * 1100)    # эмодзи занимает две единицы
    assert executed == ["echo 📁"]
    user.say("/sh " + "x" * 2000)
    assert len(executed) == 2


def test_long_or_changed_file_text_is_refused(user, calls):
    user.unlock()
    user.press("fe:" + rk("/a.py"))
    assert "документом" in user.say("def init(): pass", [ent("italic", 4, 4)])
    assert "документом" in user.say("x" * 2100)
    user.press("fe:" + rk("/a.py"))
    assert "документом" in user.say("📁" * 1100)
    user.say("вторая часть")
    assert not any("Заменить содержимое" in t for t, _ in user.bot.sent)


def test_command_survives_pin(user, executed):
    assert "PIN" in user.say("/sh uptime: 1")
    user.say("000000")
    user.say(PIN)
    assert executed == ["uptime: 1"] and auth.mode(ADMIN) is None
    user.press("term")
    auth.sess(ADMIN)["until"] = 0
    user.say("id")
    user.say(PIN)
    assert executed[1:] == ["id"] and auth.mode(ADMIN, "term")
    assert "Использование" in user.say("/sh") and len(executed) == 2


def run_now(calls, reply):
    calls.reply["exec"] = reply
    done = terminal.sess(ADMIN)
    done["busy"] = True
    return lambda bot, cmd="x": (terminal._exec_worker(SimpleNamespace(chat=SimpleNamespace(id=1), message_id=1), ADMIN, cmd),
                                  [t for t, _ in bot.sent if not t.startswith("FILE")][-1])[1]


@pytest.mark.parametrize("reply, icon", [((1, "a\n__SRVBOT__ 1 /tmp"), "❌ код 1"), ((0, "a"), "✅"), ((1, "a"), "прервано"),
                                         ((0, "<b>" * 1500 + "\n__SRVBOT__ 0 /"), "✅")])
def test_terminal_status(user, calls, reply, icon):
    text = run_now(calls, reply)(user.bot)
    assert icon in text and text.endswith(" с")   # итог на месте, даже если в выводе много «<»
    if "<b>" in reply[1]:
        assert user.bot.documents[0][1] == b"<b>" * 1500


def test_files_with_odd_names_and_sizes(user, calls):
    user.unlock()
    k = rk("/tmp/a<b>&.txt")
    calls.reply["get"] = (0, "данные")
    user.press("fg:" + k)
    assert user.bot.documents[-1] == ("⬇️ /tmp/a<b>&.txt", "данные".encode())
    calls.reply["get"] = (0, "")
    assert "пустой" in user.press("fg:" + k)
    calls.reply["head"] = (4, "начало")
    user.press("fv:" + k)
    assert "первые 64 КБ" in user.bot.documents[-1][0]
    calls.reply["stat"] = (0, "symbolic link\t5\t2026-01-01 10:00:00\t777\troot:root\tdir")
    assert "ссылка на папку" in user.press("ff:" + k)
    assert any("Открыть" in b for b in user.bot.buttons)


def test_docker_without_daemon(user, calls):
    calls.reply["dps"] = (1, "Cannot connect to the Docker daemon")
    assert "не отвечает" in user.press("dock")


def test_panel_warning_comes_from_srvctl(user, calls, monkeypatch):
    monkeypatch.setattr("srvbot.routes.firewall.PANEL_PORT", "8443")
    rules = "Status: active\n[ 1] 8443  DENY IN  Anywhere\n[ 2] 8443  ALLOW IN  Anywhere"
    calls.reply["ufwlist"] = (0, rules)
    assert "всему интернету" not in user.press("fw")
    calls.reply["ufwlist"] = (0, rules + "\nPANEL_OPEN")
    assert "всему интернету" in user.press("fw")


def show(**units):
    """Ответ systemctl show: имя → (настоящее имя, состояние)."""
    return 0, "\n\n".join(f"Id={i}.service\nNames={i}.service {n}.service\nLoadState={'loaded' if a else 'not-found'}\nActiveState={a or 'inactive'}"
                          for n, (i, a) in units.items())


def test_service_under_second_name(user, calls, monkeypatch):
    """sshd — второе имя ssh: раньше служба молча пропадала с экрана и из мониторинга."""
    monkeypatch.setattr(services, "MANAGED", ["sshd", "nginx", "opechatka"])
    calls.reply["systemctl"] = show(sshd=("ssh", "active"), nginx=("nginx", "failed"), opechatka=("opechatka", ""))
    text = user.press("sv")
    assert "🟢 sshd" in user.bot.buttons and "🔴 nginx" in user.bot.buttons
    assert "Не найдены" in text and "opechatka" in text
    calls.reply["systemctl"] = show(sshd=("ssh", "active"))
    calls.reply["journalctl"] = (0, "строка журнала")
    assert "строка журнала" in user.press("lg:" + rk("sshd"))
    assert [c for c in calls if c[0] == "journalctl"][-1][2] == "ssh.service"


def test_foreign_logs_need_pin(user, calls, monkeypatch):
    monkeypatch.setattr(services, "MANAGED", ["nginx"])
    calls.reply["journalctl"] = calls.reply["dlogs"] = (0, "пароль в логе")
    assert "пароль в логе" in user.press("lg:" + rk("nginx")) and "пароль в логе" in user.press("lg:" + rk("ssh"))
    for button in ("lg:" + rk("mysql"), "dl:" + rk("db")):
        auth.sess(ADMIN)["until"] = 0
        user.bot.sent.clear()
        assert "PIN" in user.press(button)
        assert "пароль в логе" in user.say(PIN)


def test_many_containers(user, calls):
    calls.reply["dps"] = (0, "\n".join(f"id{n}\tc{n}\timg\trunning\tUp" for n in range(130)))
    assert "Контейнеров: 130" in user.press("dock") and "1/7" in user.bot.buttons
    seen = set()
    for page in range(7):
        user.press(f"dock:p:{page}")
        seen |= {b for b in user.bot.buttons if b.startswith("🟢")}
    assert len(seen) == 130
    user.press("dock:p:99")
    assert "7/7" in user.bot.buttons


def test_media_gets_an_answer(user):
    for kind in ("photo", "video", "voice", "sticker"):
        user.bot.sent.clear()
        assert "Файл" in user.send_media(kind)


@pytest.mark.parametrize("cmd, hint", [("nohup ./a.sh", True), ("sleep 9 &", True), ("a && b", False), ("ls > x 2>&1", False), ("a & wait", False)])
def test_background_hint(user, calls, cmd, hint):
    user.unlock()
    terminal.sess(ADMIN)["busy"] = False
    user.bot.sent.clear()
    user.say("/sh " + cmd)
    assert any("systemd-run" in t for t, _ in user.bot.sent) is hint


def test_schedule_keeps_real_time(user, calls):
    calls.reply["systemctl"] = (0, "TimersCalendar={ OnCalendar=*-*-* 03:15:00 ; next }\nActiveState=active")
    user.press("sch:m:weekly")
    assert ("schedule", "weekly", "03:15") in calls
    calls.reply["systemctl"] = (0, "TimersCalendar={ OnCalendar=*-*-* 05:45:00 ; next }\nActiveState=active")   # поменяли на сервере
    user.press("sch:m:daily")
    assert ("schedule", "daily", "05:45") in calls


def test_time_chosen_while_updates_are_off(user, calls):
    calls.reply["systemctl"] = (0, "TimersCalendar={ OnCalendar=*-*-* 04:30:00 ; next }\nActiveState=inactive")
    user.press("sch")
    user.press("sch:t:06:00")
    assert "✓ 06:00" in user.bot.buttons and "✓ 04:30" not in user.bot.buttons
    user.press("sch:m:daily")
    assert [c for c in calls if c[0] == "schedule"] == [("schedule", "daily", "06:00")]


def test_slow_actions_do_not_block_buttons(user, calls, monkeypatch):
    """Долгое действие идёт в фоне, повторные нажатия второй раз его не запускают."""
    later = []
    monkeypatch.setattr(router, "bg", lambda fn, *a: later.append(fn))
    for _ in range(8):
        user.press("upd:check")
    assert len(later) == 1 and calls == []
    user.press("cl:apt")
    user.click("Да")
    user.press("cl:apt")
    assert "уже выполняется" in user.click("Да") and len(later) == 2
    for fn in later:
        fn()
    assert ("aptcheck",) in calls and ("clean", "apt") in calls and not router._running
    assert {k for k, r in router.ROUTES.items() if r.slow} == {"maint", "dock:stats", "dock:df", "dc", "dl", "sec:fresh", "upd:check",
                                                               "self", "self:go"}


def test_error_in_slow_action_is_shown(user, calls, monkeypatch):
    monkeypatch.setattr("srvbot.routes.updates.srvctl", lambda *a, **k: 1 / 0)
    assert "Ошибка" in user.press("upd:check") and not router._running


def test_answers_do_not_promise_too_much(user, calls):
    calls.reply["ufwlist"] = (1, "sudo: a password is required")
    assert "неизвестно" in user.press("fw")
    calls.reply["aptcheck"] = (100, "Err:1 archive")
    user.press("upd:check")
    assert any("скачать не удалось" in t for t, _ in user.bot.sent)
    calls.reply["unban"] = (0, "0")
    assert "не был забанен" in user.say("/unban 1.2.3.4")
    user.unlock()
    calls.reply["ufwadd"] = (4, "Rule added\nправило сохранено, но фаервол ВЫКЛЮЧЕН")
    user.press("fw:deny")
    user.say("80")
    assert user.click("Да").startswith("⚠️ правило сохранено")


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
