"""srvctl целиком: настоящий скрипт во временной папке, подменены systemd, права и удаление вне этой папки."""
import os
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
outside() { shift; bash "$TOP/s.sh" "$@"; }
outside_in() { outside "$@"; }
systemd-run() {   # опции — в args, саму программу запускаем с тем же stdin
  printf '%s\n' "$@" > "$TOP/args"
  while [[ $1 == -* ]]; do
    case $1 in -E) export "${2?}"; shift 2 ;; -p) shift 2 ;; *) shift ;; esac
  done
  "$@"
}
systemctl() {
  case $1 in
    stop) [ ! -f "$TOP/live" ] || { cat "$TOP/live" >> "$TOP/bot/app.db"; rm "$TOP/live"; } ;;   # запись в последний момент
    is-active) ! grep -q BROKEN "$TOP/bot/main.py" ;;
  esac
}
journalctl() { :; }
sshd() { echo "port 2222"; }
ufw() { if [ "$1" = status ]; then cat "$TOP/rules"; else echo "UFW $*"; fi; }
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


def backups(box):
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
    assert "avail/site" in link('s put "$TOP/enabled/site"', "новое\n".encode())
    assert link("cat avail/site; [ -L enabled/site ] && echo ссылка; ls enabled; cat avail/site.bak-*") == "новое\nссылка\nsite\nold\n"
    link("ln -s /no/such/file enabled/dead")
    assert "несуществующий" in link('s put "$TOP/enabled/dead"', b"x")


@pytest.mark.parametrize("args, ok", [
    ("_ufwadd deny tcp 2222", False), ("_ufwadd deny any 2000:3000", False), ("_ufwadd deny tcp 02222", False),
    ("_ufwadd deny tcp 2222 0.0.0.0/0", False), ("_ufwadd deny udp 2222", True), ("_ufwadd deny tcp 2222 1.2.3.4", True),
    ("_ufwadd deny tcp 22", True), ("_ufwadd allow tcp 2222", True), ("_ufwrestrict 2222 1.2.3.4", False),
    ("_ufwrestrict 9000 1.2.3.4", True), ("_ufwban 0.0.0.0/0", False), ("_ufwban ::/0", False), ("_ufwban 1.2.3.4", True),
    ("_ufwdel 1", False), ("_ufwdel 2", True)])
def test_firewall_cannot_lock_out_ssh(box, args, ok):
    """SSH здесь на порту 2222, а не на 22."""
    put(box.dir, {"rules": "[ 1] 2222/tcp    ALLOW IN    Anywhere\n[ 2] 9000/tcp    ALLOW IN    Anywhere\n"})
    assert ("UFW " in (out := box("s " + args))) is ok, out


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
