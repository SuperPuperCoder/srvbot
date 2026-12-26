"""srvctl целиком: настоящий скрипт во временной папке, подменены systemd, права и удаление вне этой папки."""
import os
import re
import subprocess
import sys

import pytest

from conftest import ROOT
from test_project import BASH

pytestmark = pytest.mark.skipif(not BASH, reason="нужен bash")

STUBS = r"""
# Тест не может ничего удалить на машине, даже если защита в srvctl сломается
only_here() {
  local x
  for x in "$@"; do
    case $x in -*|"$TOP"/*|/tmp/tmp.*) ;; *) echo "УДАЛИЛ БЫ $x"; return 1 ;; esac
  done
}
rm() { only_here "$@" && command rm "$@"; }
rmdir() { only_here "$@" && command rmdir "$@"; }
logger() { echo "$*" >> "$TOP/journal"; }
sleep() { :; }
flock() { [ ! -f "$TOP/locked" ]; }
outside() { shift; echo "$1" >> "$TOP/outside"; bash "$TOP/s.sh" "$@"; }
outside_in() { outside "$@"; }
systemd-run() {   # опции — в args, саму программу запускаем с тем же stdin
  printf '%s\n' "$@" > "$TOP/args"
  while [[ $1 == -* ]]; do
    case $1 in --uid=*) shift ;; -E) export "${2?}"; shift 2 ;; -p) shift 2 ;; *) shift ;; esac
  done
  "$@"
}
systemctl() {
  case $1 in
    stop) [ -f "$TOP/stubborn" ] || touch "$TOP/stopped"
          [ ! -f "$TOP/live" ] || { cat "$TOP/live" >> "$TOP/bot/app.db"; rm "$TOP/live"; } ;;   # запись в последний момент
    reset-failed) echo "reset $2" >> "$TOP/journal" ;;
    start) rm -f "$TOP/stopped" ;;
    show) if grep -q LOOP "$TOP/bot/main.py"; then echo x >> "$TOP/loops"; wc -l < "$TOP/loops"; else echo 0; fi ;;
    is-active) [ $# = 2 ] && cat "$TOP/state" 2>/dev/null
               [ ! -f "$TOP/stopped" ] && ! grep -qs BROKEN "$TOP/bot/main.py" ;;
  esac
}
journalctl() { :; }
sshd() { echo "port 2222"; }
docker() { cat "$TOP/docker" 2>/dev/null; }
# Модель ufw: правила v4 идут перед v6, новое — в конец (prepend — в начало), такое же с другим действием меняется на месте
ufw() {
  local r="$TOP/rules" act where=end to="" from="" proto="" x f
  if [ "$1" = status ]; then
    if [ -f "$TOP/off" ]; then echo "Status: inactive"; return; fi
    echo "Status: active"; [ "${2:-}" != numbered ] || awk 'NF {printf "[%2d] %s\n", ++n, $0}' "$r"; return
  fi
  [ "$1" = --force ] && shift
  [ "$1" = delete ] && { where=del; shift; }
  [ "$1" = prepend ] && { where=top; shift; }
  if [[ $1 =~ ^[0-9]+$ ]]; then sed -i "$1d" "$r"; echo "Rule deleted"; return; fi
  act=${1^^}; shift
  while [ $# -gt 0 ]; do
    case $1 in proto) proto=/$2 ;; from) from=$2 ;; port) to=$2 ;; esac; shift 2
  done
  [ -n "$to" ] && to=$to$proto || to=Anywhere
  for f in "" " (v6)"; do
    [ -n "$f" ] && [ "$from" != any ] && continue
    x=${from%/32}; [ "$from" = any ] && x=Anywhere$f
    if [ $where = del ]; then grep -vxF "$to$f  $act IN  $x" "$r" > "$r.n"
    elif [ $where = top ]; then
      if [ -z "$f" ]; then { echo "$to  $act IN  $x"; cat "$r"; } > "$r.n"
      else { grep -v '(v6)' "$r"; echo "$to$f  $act IN  $x"; grep '(v6)' "$r"; } > "$r.n"; fi
    elif grep -qE "^${to//\//\\/}${f:+ \(v6\)}  [A-Z]+ IN  ${x//[()]/.}$" "$r"; then
      sed -E "s#^($to${f:+ \(v6\)})  [A-Z]+ IN  (${x//[()]/.})\$#\1  $act IN  \2#" "$r" > "$r.n"
    elif [ -z "$f" ]; then { grep -v '(v6)' "$r"; echo "$to  $act IN  $x"; grep '(v6)' "$r"; } > "$r.n"
    else { cat "$r"; echo "$to$f  $act IN  $x"; } > "$r.n"; fi
    mv "$r.n" "$r"
  done
  echo "Rule added"
}
python3() {
  local a=() x
  for x in "$@"; do
    if [[ $x == /* ]] && command -v cygpath >/dev/null; then x=$(cygpath -m "$x"); fi
    a+=("$x")
  done
  PYTHONUTF8=1 MSYS2_ARG_CONV_EXCL='*' "$PY" "${a[@]}" | tr -d '\r'
}
"""


@pytest.fixture
def box(tmp_path):
    """Папка с ботом demo и функция sh(команда bash) → вывод; внутри доступна s — srvctl."""
    text = (ROOT / "scripts/srvctl").read_text(encoding="utf-8")
    for old, new in (("BOTS_D=/etc/srvbot/bots.d", 'BOTS_D="$TOP/bots.d"'), ("POLICY=/etc/srvbot/policy", 'POLICY="$TOP/policy"'),
                     ("CONF=/etc/srvbot/config.env", 'CONF="$TOP/config.env"'),
                     ("BK=/var/backups/srvbot-deploy", 'BK="$TOP/bk"'), ("\ncmd=${1:-}\n", STUBS + "\ncmd=${1:-}\n")):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (tmp_path / "s.sh").write_text(text, encoding="utf-8", newline="\n")
    (tmp_path / "policy").write_text("ALLOW_ADMIN=1\n", newline="\n")

    def sh(code, inp=b""):
        head = 'export TOP="$(pwd -P)"; s() { bash s.sh "$@"; }\n'
        r = subprocess.run([BASH, "-c", head + code], cwd=tmp_path, input=inp, capture_output=True, timeout=60,
                           env={**os.environ, "PY": sys.executable, "MSYS": "winsymlinks:sys"})
        return (r.stdout + r.stderr).decode("utf-8", "replace")
    sh("mkdir -p bots.d bot; "
       'printf \'DIR="%s/bot"\\nUNITS="demo-bot"\\nCHECK="main.py"\\nSECRETS="users.dat settings.py"\\n\' "$TOP" > bots.d/demo.conf')
    sh.dir = tmp_path
    return sh


def put(folder, files):
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


def get(folder, name):
    return (folder / name).read_text(encoding="utf-8")


def backups(box):   # без списков .added
    return sorted(p.name for p in (box.dir / "bk").glob("*.tar.gz"))


ZIP = """import sys, zipfile
z = zipfile.ZipFile("new.zip", "w")
for a in sys.argv[1:]:
    n, _, t = a.partition("=")
    z.writestr(n, t)
"""


def deploy(box, *files):
    subprocess.run([sys.executable, "-c", ZIP, *files], cwd=box.dir, check=True)
    return box("s _deploy demo", (box.dir / "new.zip").read_bytes())


def test_rollback_returns_code_but_keeps_data(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1", "app.db": "10 users\n", "app.db-wal": "old wal", "users.dat": "old", "settings.py": "s1", "gone.db": "saved"})
    out = deploy(box, "main.py=v2", "app.db=пустая", "settings.py=s2")
    assert "RESULT ok" in out and get(bot, "main.py") == "v2" and get(bot, "app.db") == "10 users\n", out
    (box.dir / "bk" / backups(box)[0]).rename(box.dir / "bk/demo-20200101-000000.tar.gz")
    # бот поработал: база выросла, журнал слился с ней, одна база потерялась
    put(bot, {"app.db": "500 users\n", "users.dat": "new"})
    (bot / "app.db-wal").unlink()
    (bot / "gone.db").unlink()
    put(box.dir, {"live": "+1 user\n"})
    out = box("s rollback demo demo-20200101-000000.tar.gz")
    assert "RESULT ok" in out, out
    assert get(bot, "main.py") == "v1" and get(bot, "settings.py") == "s1"
    assert get(bot, "app.db") == "500 users\n+1 user\n" and get(bot, "users.dat") == "new"
    assert not (bot / "app.db-wal").exists()       # старый журнал испортил бы новую базу
    assert get(bot, "gone.db") == "saved"          # а пропавшая база возвращается
    # перед откатом сохранено всё, что было, уже после остановки бота
    assert box(f"tar xzOf bk/{backups(box)[-1]} ./app.db ./main.py").count("+1 user") == 1


def test_failed_deploy_keeps_last_records(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1", "app.db": "10\n"})
    put(box.dir, {"live": "11\n"})
    out = deploy(box, "main.py=BROKEN")
    assert "RESULT rolledback" in out and get(bot, "main.py") == "v1" and get(bot, "app.db") == "10\n11\n", out
    assert box(f"tar xzOf bk/{backups(box)[-1]} ./app.db") == "10\n11\n"


def test_backups_of_similar_bots_do_not_mix(box):
    put(box.dir / "bot", {"main.py": "v1"})
    (box.dir / "bk").mkdir()
    put(box.dir / "bk", {f"{bot}-2020010{n}-000000.tar.gz": "x" for bot in ("demo", "demo-2") for n in range(1, 8)})
    assert "RESULT ok" in deploy(box, "main.py=v2")
    names = backups(box)
    assert sum(n.startswith("demo-2-") for n in names) == 7 and len(names) == 7 + 5
    assert "demo-2-" not in box("s backups demo")


def test_wrong_user_is_not_root(box):
    put(box.dir / "bot", {"main.py": "v1"})
    conf = get(box.dir, "bots.d/demo.conf")
    put(box.dir, {"bots.d/demo.conf": conf + 'USER="Root;id"\n'})
    assert "неизвестный бот" in box("s _deploy demo")
    put(box.dir, {"bots.d/demo.conf": conf + 'USER="no-such-user-x"\n'})
    assert "нет пользователя" in box("s _deploy demo")


@pytest.fixture
def link(box):
    if "ДА" not in box("mkdir -p avail enabled; echo old > avail/site; ln -s ../avail/site enabled/site; [ -L enabled/site ] && echo ДА"):
        pytest.skip("нет прав на создание ссылок")
    return box


def test_rm_removes_link_not_file(link):
    assert "только ссылка" in link('s rm "$TOP/enabled/site"')
    assert link("cat avail/site; [ -L enabled/site ] || echo нет") == "old\nнет\n"
    # папка по пути — тоже ссылка; косая черта в конце не меняет смысла
    link('ln -s avail via; echo x > avail/two; s rm "$TOP/via/two"; s rm "$TOP/via/"')
    assert link("ls avail; [ -L via ] || echo нет") == "site\nнет\n"


@pytest.mark.parametrize("path", ["/etc", "/etc/", "/etc/ssh/x", "/etc/../etc/ssh/x", "/etc/ssh/.", "/bin", "/usr/..", "/"])
def test_rm_still_protects_system_paths(box, path):
    out = box(f"s _rm {path}")
    assert "запрещено" in out and "УДАЛИЛ БЫ" not in out


def test_put_writes_through_link(link):
    assert "avail/site" in link('s put "$TOP/enabled/site" 11', "новое\n".encode())
    assert link("cat avail/site; [ -L enabled/site ] && echo ссылка; ls enabled; cat avail/site.bak-*") == "новое\nссылка\nsite\nold\n"
    link("ln -s /no/such/file enabled/dead")
    assert "несуществующий" in link('s put "$TOP/enabled/dead" 1', b"x")


@pytest.mark.parametrize("args, ok", [
    ("_ufwadd deny tcp 2222", False), ("_ufwadd deny any 2000:3000", False), ("_ufwadd deny tcp 02222", False),
    ("_ufwadd deny tcp 2222 0.0.0.0/0", False), ("_ufwadd deny udp 2222", True), ("_ufwadd deny tcp 2222 1.2.3.4", True),
    ("_ufwadd deny tcp 22", True), ("_ufwadd allow tcp 2222", True), ("_ufwrestrict 2222 1.2.3.4", False),
    ("_ufwrestrict 9000 1.2.3.4", True), ("_ufwban 0.0.0.0/0", False), ("_ufwban ::/0", False), ("_ufwban 1.2.3.4", True),
    ("_ufwdel 1", False), ("_ufwdel 2", True)])
def test_firewall_cannot_lock_out_ssh(box, args, ok):
    """SSH здесь на порту 2222, а не на 22."""
    before = "2222/tcp    ALLOW IN    Anywhere\n9000/tcp    ALLOW IN    Anywhere\n"
    put(box.dir, {"rules": before})
    out = box("s " + args)
    assert (get(box.dir, "rules") != before) is ok, out


OPEN = "22/tcp  ALLOW IN  Anywhere\n80/tcp  ALLOW IN  Anywhere\n8000:9000/tcp  ALLOW IN  Anywhere\n80/tcp (v6)  ALLOW IN  Anywhere (v6)\n"


def rules(box):
    return [" ".join(x.split()) for x in get(box.dir, "rules").splitlines()]


def test_closed_port_is_really_closed(box):
    """Запрет в конце списка не действует: раньше срабатывает старое разрешение."""
    put(box.dir, {"rules": OPEN})
    assert "порт 80 закрыт для всех" in box("s _ufwadd deny any 80")
    assert rules(box)[0] == "80 DENY IN Anywhere" and rules(box).index("80 (v6) DENY IN Anywhere (v6)") < rules(box).index(
        "80/tcp (v6) ALLOW IN Anywhere (v6)")
    box("s _ufwadd deny any 80")
    assert rules(box).count("80 DENY IN Anywhere") == 1


def test_open_port_behind_a_ban_is_not_called_open(box):
    put(box.dir, {"rules": OPEN})
    box("s _ufwadd deny any 443")
    out = box("s _ufwadd allow tcp 443; echo code=$?")
    assert "раньше срабатывает запрет № 1" in out and "code=4" in out
    assert "порт 443 открыт для 5.5.5.5" in box("s _ufwadd allow tcp 443 5.5.5.5") and rules(box)[0].endswith("5.5.5.5")
    assert "порт 7000 открыт для всех" in box("s _ufwadd allow tcp 7000")


def test_restrict_beats_ranges_and_old_permissions(box):
    put(box.dir, {"rules": OPEN})
    assert "только для 1.2.3.4" in box("s _ufwrestrict 8443 1.2.3.4")
    assert rules(box)[:2] == ["8443 ALLOW IN 1.2.3.4", "8443 DENY IN Anywhere"]
    box("s _ufwrestrict 8443 5.6.7.8")
    assert rules(box)[:2] == ["8443 ALLOW IN 5.6.7.8", "8443 DENY IN Anywhere"]


def test_firewall_says_when_rule_has_no_effect(box):
    put(box.dir, {"rules": OPEN, "docker": "0.0.0.0:80->80/tcp, 127.0.0.1:81->81/tcp\n0.0.0.0:9100-9110->1-11/tcp\n"})
    for port, bypass in (("80", True), ("81", False), ("9105", True), ("9111", False)):
        out = box(f"s _ufwadd deny tcp {port}; echo code=$?")
        assert ("Docker" in out and "code=4" in out) is bypass, out
    put(box.dir, {"off": ""})
    out = box("s _ufwban 1.2.3.4; echo code=$?")
    assert "ВЫКЛЮЧЕН" in out and "code=4" in out


def test_deleting_half_of_a_rule_is_reported(box):
    put(box.dir, {"rules": OPEN})
    assert "осталось для IPv6, номер 3" in box("s _ufwdel 2")
    assert "правило удалено" in box("s _ufwdel 3")


SSH_ANY, SSH_ONE = "2222/tcp  ALLOW IN  Anywhere", "2222/tcp  ALLOW IN  10.9.9.9"


@pytest.mark.parametrize("before, n, ok", [
    ([SSH_ANY, SSH_ONE], 1, False),                                    # остался бы только чужой адрес
    ([SSH_ANY, SSH_ONE], 2, True),
    (["2220:2230/tcp  ALLOW IN  Anywhere"], 1, False),                 # SSH открыт только диапазоном
    (["2220:2230/tcp  ALLOW IN  Anywhere", SSH_ANY], 2, True),
    (["22,2222/tcp  LIMIT IN  Anywhere"], 1, False),
    (["Anywhere  ALLOW IN  Anywhere"], 1, False),
    ([SSH_ONE], 1, False), ([SSH_ONE, "2222  ALLOW IN  10.8.8.8"], 1, True),
    ([SSH_ANY, "2222  DENY IN  Anywhere", "2222  ALLOW IN  Anywhere"], 1, False),   # второе разрешение закрыто запретом
    (["2222  DENY IN  Anywhere", SSH_ANY], 1, True), (["2222/udp  ALLOW IN  Anywhere"], 1, True),
    ([SSH_ANY, "2222/tcp (v6)  ALLOW IN  Anywhere (v6)"], 2, False),
    ([SSH_ANY, "2222/tcp on eth0  ALLOW IN  Anywhere"], 1, False), (["80/tcp  ALLOW IN  Anywhere"], 1, True)])
def test_ssh_stays_open_after_deleting_a_rule(box, before, n, ok):
    put(box.dir, {"rules": "\n".join(before) + "\n"})
    out = box(f"s _ufwdel {n}")
    assert (len(rules(box)) < len(before)) is ok and ("не удаляю" in out) is not ok, out


def test_panel_state_respects_denials(box):
    put(box.dir, {"rules": "8443  DENY IN  Anywhere\n8443  ALLOW IN  Anywhere\n", "config.env": "PANEL_PORT=8443\n"})
    assert "PANEL_OPEN" not in box("s ufwlist") and "8443) не открыта" in box("s audit")
    put(box.dir, {"rules": "8000:9000/tcp  ALLOW IN  Anywhere\n"})
    assert "PANEL_OPEN" in box("s ufwlist") and "8443) открыта" in box("s audit")


@pytest.mark.parametrize("args", ["_ufwban 0.0.0.0/1", "_ufwban 2000::/3", "_ufwadd deny tcp 2222 128.0.0.0/1"])
def test_half_of_internet_is_not_banned(box, args):
    put(box.dir, {"rules": OPEN})
    box("s " + args)
    assert rules(box)[0] == "22/tcp ALLOW IN Anywhere"


def test_start_after_many_failures(box):
    put(box.dir, {"state": "active\n"})
    box("s svcany start nginx")
    assert "reset nginx" in get(box.dir, "journal")


@pytest.mark.parametrize("cmd, end", [("exit 3", "__SRVBOT__ 3 "), ("cd /; false", "__SRVBOT__ 1 /"), ("echo ok", "__SRVBOT__ 0 "),
                                      ("head -c 900000 /dev/zero | tr '\\0' x; exit 7", "__SRVBOT__ 7 ")])
def test_exec_always_reports_code(box, cmd, end):
    out = box("s exec /", cmd.encode())
    assert end in out[-300:] and len(out) < 402000
    assert ("пропущена" in out) is ("900000" in cmd)


def test_real_tmp_is_shown(box):
    """У службы srvbot своя /tmp, поэтому настоящую читаем снаружи."""
    box("s ls /tmp; s stat /var/tmp/../tmp/x; s ls /usr")
    assert get(box.dir, "outside").split() == ["_ls", "_stat"]


def test_only_beginning_of_big_file_is_marked(box):
    put(box.dir, {"big": "x\n" * 40000, "small": "x\n"})
    assert "code=4" in box('s _head "$TOP/big" | tail -c 1; echo code=${PIPESTATUS[0]}')
    assert "code=0" in box('s _head "$TOP/small"; echo code=$?')


def test_manual_rollback_removes_new_files(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1", "utils.py": "u1"})
    assert "RESULT ok" in deploy(box, "main.py=v2", "utils/__init__.py=пакет", "new.db=данные")
    (bot / "utils/__pycache__").mkdir()
    put(bot, {"utils/__pycache__/x.pyc": "x", "log.txt": "написал сам бот"})
    first = backups(box)[0]
    for suffix in ("", ".added"):
        (box.dir / "bk" / (first + suffix)).rename(box.dir / ("bk/demo-20200101-000000.tar.gz" + suffix))
    assert "RESULT ok" in deploy(box, "main.py=v3", "more.py=1")
    out = box("s rollback demo demo-20200101-000000.tar.gz")
    assert "RESULT ok" in out and "4.4.1" not in out, out
    assert not (bot / "utils").exists() and not (bot / "more.py").exists() and get(bot, "main.py") == "v1"
    assert get(bot, "new.db") == "данные" and get(bot, "log.txt") == "написал сам бот"


def test_rollback_there_and_back(box):
    """v1 → v2 → откат → возврат на v2 → снова откат: возврат тоже добавляет файлы, и их надо убрать."""
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1", "utils.py": "u1", ".env": "TOKEN=1", "app.db": "база"})
    assert "RESULT ok" in deploy(box, "main.py=v2", "utils/__init__.py=пакет", "новый.py=1", "extra.db=данные")
    v1 = backups(box)[-1]
    assert "RESULT ok" in box("s rollback demo " + v1) and not (bot / "utils").exists()
    v2 = backups(box)[-1]
    put(bot, {".env": "TOKEN=2", "app.db": "база выросла"})
    assert "RESULT ok" in box("s rollback demo " + v2) and (bot / "utils/__init__.py").exists() and get(bot, "main.py") == "v2"
    again = backups(box)[-1]
    assert len({v1, v2, again}) == 3
    assert "RESULT ok" in box("s rollback demo " + again)
    assert sorted(p.name for p in bot.iterdir()) == [".env", "app.db", "extra.db", "main.py", "utils.py"]
    assert (get(bot, "main.py"), get(bot, ".env"), get(bot, "app.db")) == ("v1", "TOKEN=2", "база выросла")


def test_rollback_to_broken_version_still_remembers_files(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "BROKEN", "utils.py": "u1", "only_old.py": "1"})
    assert "RESULT ok" in deploy(box, "main.py=v2")
    (bot / "only_old.py").unlink()
    assert "RESULT fail" in box("s rollback demo " + backups(box)[-1])
    assert "RESULT ok" in box("s rollback demo " + backups(box)[-1])
    assert get(bot, "main.py") == "v2" and not (bot / "only_old.py").exists()


def test_unreadable_backup_changes_nothing(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1"})
    assert "RESULT ok" in deploy(box, "main.py=v2", "new.py=1")
    put(box.dir / "bk", {backups(box)[-1]: "не архив"})
    out = box("s rollback demo " + backups(box)[-1])
    assert "RESULT fail" in out and "не читается" in out and get(bot, "main.py") == "v2" and (bot / "new.py").exists()


def test_backups_of_one_second_do_not_overwrite(box):
    """Часы стоят, пока скрипт не подождёт: копия отката не должна затереть копию деплоя."""
    clock = 'date() { [ -f "$TOP/later" ] && echo 20260101-000001 || echo 20260101-000000; }\nsleep() { touch "$TOP/later"; }\n'
    text = get(box.dir, "s.sh")
    put(box.dir, {"s.sh": text.replace("\ncmd=${1:-}\n", "\n" + clock + "cmd=${1:-}\n", 1)})
    (box.dir / "bk").mkdir()
    put(box.dir / "bk", {"demo-20260101-000000.tar.gz": "прежняя"})
    put(box.dir / "bot", {"main.py": "v1"})
    assert "RESULT ok" in deploy(box, "main.py=v2")
    assert backups(box) == ["demo-20260101-000000.tar.gz", "demo-20260101-000001.tar.gz"]
    assert get(box.dir / "bk", "demo-20260101-000000.tar.gz") == "прежняя"


def release_box(box, version="4.6", inside=None, broken=""):
    """Папка вместо GitHub: srvctl скачивает из неё по-настоящему, а «установщик» только пишет, что запущен."""
    import hashlib
    import zipfile
    rel = box.dir / "rel" / ("v" + version)
    rel.mkdir(parents=True)
    (box.dir / "app/src/srvbot").mkdir(parents=True)
    put(box.dir / "app/src/srvbot", {"__init__.py": 'VERSION = "4.5"\n'})
    put(rel, {"inst.sh": 'echo "установщик $1" > "$TOP/installed"\n'})
    with zipfile.ZipFile(rel / "bot.zip", "w") as z:
        z.writestr("src/srvbot/__init__.py", f'VERSION = "{inside or version}"\n')
    put(rel, {"SHA256SUMS": "".join(f"{hashlib.sha256((rel / n).read_bytes()).hexdigest()}  {n}\n" for n in ("bot.zip", "inst.sh"))})
    if broken:
        with open(rel / broken, "ab") as f:
            f.write(b"#")
    text = get(box.dir, "s.sh")
    for name, value in (("RELEASES", (box.dir / "rel").as_uri()), ("APP", "$TOP/app"), ("SELF_DIR", "$TOP/self"), ("SELF_LOG", "$TOP/self.log")):
        text, n = re.subn(rf"(?m)^{name}=.*$", lambda _: f'{name}="{value}"', text)
        assert n == 1, name
    text = text.replace("\ncmd=${1:-}\n", '\nsystemctl() { [ -f "$TOP/busy" ]; }\ncmd=${1:-}\n', 1)
    put(box.dir, {"s.sh": text})


def test_selfupdate(box):
    release_box(box)
    out = box("s selfupdate 4.6")
    assert "запущено" in out and get(box.dir, "installed") == "установщик update\n", out
    args = get(box.dir, "args")
    assert "--unit=srvbot-selfupdate" in args and "srvbot-recover" in args and "--wait" not in args   # своя служба: переживёт перезапуск бота


@pytest.mark.parametrize("kw, ver, why", [({"broken": "inst.sh"}, "4.6", "inst.sh не совпала"), ({"broken": "bot.zip"}, "4.6", "bot.zip не совпала"),
                                          ({"inside": "4.4"}, "4.6", "другая версия"), ({}, "4.7", "не скачался"), ({"version": "4.4"}, "4.4", "не новее"),
                                          ({"version": "4.5"}, "4.5", "не новее"), ({}, "../4.6", "недопустимая"), ({}, "4.6;id", "недопустимая")])
def test_selfupdate_refuses(box, kw, ver, why):
    release_box(box, **kw)
    out = box(f"s selfupdate '{ver}'; echo code=$?")
    assert why in out and "code=0" not in out and not (box.dir / "installed").exists(), out


def test_selfupdate_needs_admin_and_runs_once(box):
    release_box(box)
    put(box.dir, {"busy": ""})
    assert "уже идёт" in box("s selfupdate 4.6")
    (box.dir / "busy").unlink()
    put(box.dir, {"policy": "ALLOW_ADMIN=0\n"})
    assert "запрещено политикой" in box("s selfupdate 4.6") and not (box.dir / "installed").exists()


def test_two_deploys_at_once_are_refused(box):
    put(box.dir / "bot", {"main.py": "v1"})
    put(box.dir, {"locked": ""})
    out = deploy(box, "main.py=v2")
    assert "ещё идёт" in out and "RESULT fail" in out and get(box.dir / "bot", "main.py") == "v1"


@pytest.mark.parametrize("act, state, code", [("start", "active", 0), ("restart", "failed", 1), ("start", "activating", 1),
                                              ("stop", "active", 1), ("stop", "inactive", 0), ("start", "inactive", 0)])
def test_service_result_is_checked(box, act, state, code):
    put(box.dir, {"state": state + "\n"})
    assert f"code={code}" in box(f"s svcany {act} nginx; echo code=$?")


def test_bot_that_restarts_in_a_loop_is_not_working(box):
    put(box.dir / "bot", {"main.py": "v1"})
    out = deploy(box, "main.py=LOOP")
    assert "RESULT rolledback" in out and get(box.dir / "bot", "main.py") == "v1", out


def test_failed_deploy_removes_new_files(box):
    bot = box.dir / "bot"
    put(bot, {"main.py": "v1", "utils.py": "u1"})
    out = deploy(box, "main.py=BROKEN", "utils/__init__.py=новый пакет перекрыл бы utils.py", "utils/a/b.py=x", "new.db=данные")
    assert "RESULT rolledback" in out and not (bot / "utils").exists() and get(bot, "utils.py") == "u1", out
    assert get(bot, "new.db") == "данные"


def test_running_bot_is_not_overwritten(box):
    put(box.dir / "bot", {"main.py": "v1"})
    put(box.dir, {"stubborn": ""})
    out = deploy(box, "main.py=v2")
    assert "не остановилась" in out and "RESULT fail" in out and get(box.dir / "bot", "main.py") == "v1"


def test_incomplete_upload_does_not_replace_file(box):
    put(box.dir, {"a.txt": "старое"})
    out = box('s _put "$TOP/a.txt" 10; echo code=$?', b"12345")
    assert "не полностью" in out and "code=1" in out and get(box.dir, "a.txt") == "старое"
    assert not list(box.dir.glob(".srvbot-upload*"))
    assert "5 байт" in box('s _put "$TOP/a.txt" 5', b"12345") and get(box.dir, "a.txt") == "12345"
    assert "размер" in box('s _put "$TOP/a.txt"', b"1")


def test_unit_name_cannot_be_an_option(box):
    assert "недопустимое имя" in box("s svcany stop -Hroot@example.com")


def test_exec_hides_command(box):
    out = box("s exec /", b"echo $((40+2)) hunter22; cd /usr; cat; false")
    assert "42 hunter22" in out and out.rstrip().endswith("__SRVBOT__ 1 /usr"), out
    assert "SRVBOT_CWD=/" in get(box.dir, "args") and "hunter22" not in get(box.dir, "args")
    for secret in ("PGPASSWORD=hunter22 true", "135790"):
        box("s exec /", secret.encode())
    journal = get(box.dir, "journal")
    assert "program=echo" in journal and "hunter22" not in journal and "135790" not in journal
