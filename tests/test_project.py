"""Сборка, установщик и порядок в репозитории."""
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import build
import deploy
from conftest import ROOT

GIT = shutil.which("git")


def find_bash():
    if sys.platform != "win32":
        return shutil.which("bash")
    for up in Path(GIT).parents if GIT else ():   # bash из Git for Windows, а не заглушка WSL из System32
        if (up / "bin/bash.exe").is_file() and (up / "git-bash.exe").is_file():
            return str(up / "bin/bash.exe")
    return None


BASH = find_bash()


def test_zip_is_complete_and_reproducible(tmp_path):
    a, b = build.build(tmp_path / "a.zip"), build.build(tmp_path / "b.zip")
    assert a[2] == b[2]
    names = set(zipfile.ZipFile(a[0]).namelist())
    assert {"src/srvbot/__main__.py", "src/srvbot/mcp.py", "src/srvbot/routes/ai.py", "scripts/srvctl", "scripts/vps-autoupdate.sh"} <= names
    assert not any("env" in n or "old" in n for n in names)


def test_versions_match_installer():
    inst = (ROOT / "inst.sh").read_text(encoding="utf-8")
    proj = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pins = re.findall(r'"([A-Za-z]+==[0-9.]+)"', proj)
    assert len(pins) == 3 and all(f'"{p}"' in inst for p in pins)


def test_deploy_commands():
    conf = deploy.load_config("DEPLOY_HOST=admin@example.com\nDEPLOY_PORT=2222\n# x\nмусор")
    first, copy, last = deploy.commands(conf, "bot.zip", force=True)
    assert first[:4] == ["ssh", "-p", "2222", "admin@example.com"] and copy[:3] == ["scp", "-P", "2222"]
    assert last[-1].endswith("sudo bash inst.sh update --force")


@pytest.mark.parametrize("text", ["", "DEPLOY_HOST=-oProxyCommand=x", "DEPLOY_HOST=a b", "DEPLOY_HOST=a\nDEPLOY_DIR=/x;reboot",
                                  "DEPLOY_HOST=a\nDEPLOY_DIR=/x/../y", "DEPLOY_HOST=a\nDEPLOY_KEY=/no/such/key"])
def test_deploy_config_is_validated(text):
    with pytest.raises(SystemExit):
        deploy.load_config(text)


@pytest.mark.skipif(not GIT or not (ROOT / ".git").exists(), reason="не git-репозиторий")
def test_no_secrets_in_repo():
    files = subprocess.run([GIT, "ls-files", "-co", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8").stdout.split("\0")
    rx = re.compile(r"\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b|\bsk-[A-Za-z0-9_-]{20,}|\b[a-z]+api-[A-Za-z0-9]{12,}|gh[pousr]_[A-Za-z0-9]{30,}"
                    r"|scrypt:[0-9a-f]{32}:[0-9a-f]{64}|BEGIN [A-Z ]*PRIVATE KEY")
    for name in filter(None, files):
        p = ROOT / name
        assert not name.startswith("old/") and not (name.endswith(".env") or name == "state.json"), name
        if p.is_file():
            assert not rx.search(p.read_text(encoding="utf-8", errors="replace")), f"похоже на секрет: {name}"


@pytest.mark.skipif(not BASH, reason="нужен bash")
def test_srvctl_reads_user_choice(tmp_path):
    """Аудит доходит до конца, а службы и порт берутся из config.env; мусор в нём отбрасывается."""
    (tmp_path / "config.env").write_text("MANAGED_UNITS=nginx $(id) a;b srvbot\nPANEL_PORT=9000\n", encoding="utf-8", newline="\n")
    text = (ROOT / "scripts/srvctl").read_text(encoding="utf-8").replace("CONF=/etc/srvbot/config.env", "CONF=./config.env")
    stubs = "systemctl() { echo \"SYS $*\"; }; sshd() { :; }; ufw() { echo 'Status: active'; echo '[ 1] 9000  ALLOW IN  Anywhere'; }; apt() { :; }\n"
    (tmp_path / "s.sh").write_text(text.replace("cmd=${1:-}\n", stubs + "cmd=${1:-}\n", 1), encoding="utf-8", newline="\n")

    def srvctl(*args):
        return subprocess.run([BASH, "s.sh", *args], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    r = srvctl("audit")
    assert "порт 9000) открыта всему" in r.stdout and "SSH-ключей у root" in r.stdout and "unbound" not in r.stderr, r.stderr
    assert "SYS restart nginx" in srvctl("svc", "restart", "nginx").stdout
    for unit in ("srvbot", "a;b", "cron"):
        assert "недопустимая служба" in srvctl("svc", "stop", unit).stdout
    (tmp_path / "config.env").write_text("PANEL_PORT=\n", encoding="utf-8")
    assert "панель" not in srvctl("audit").stdout


def test_update_source_is_the_same_everywhere():
    """Бот смотрит версию и srvctl скачивает её из одного репозитория."""
    from srvbot.config import REPO
    assert f"\nRELEASES=https://github.com/{REPO}/releases/download " in (ROOT / "scripts/srvctl").read_text(encoding="utf-8")


@pytest.mark.skipif(not BASH, reason="нужен bash")
def test_mcp_dirs_are_checked_by_installer(tmp_path):
    text = (ROOT / "inst.sh").read_text(encoding="utf-8")
    fn = text[text.index("mcp_dir() {"):text.index("mode_mcp() {")]
    (tmp_path / "t.sh").write_text("warn() { echo \"$*\"; }\n" + fn + 'for d in "$@"; do mcp_dir "$d" 2>/dev/null || echo "НЕТ $d"; done\n',
                                   encoding="utf-8", newline="\n")
    r = subprocess.run([BASH, "t.sh", "/usr/bin", "/", "/../etc", "usr", "/no/such", "/proc", "/usr;id"], cwd=tmp_path, capture_output=True,
                       text=True, encoding="utf-8")
    assert r.stdout.split("\n")[:-1] == ["/usr/bin", "НЕТ /", "НЕТ /../etc", "НЕТ usr", "НЕТ /no/such", "НЕТ /proc", "НЕТ /usr;id"]


@pytest.mark.skipif(not BASH, reason="нужен bash")
def test_mcp_write_access_is_checked(tmp_path):
    """Режим «полный» на папке root раньше включался молча, а правки потом не проходили."""
    text = (ROOT / "inst.sh").read_text(encoding="utf-8")
    fn = text[text.index("check_mcp_access() {"):text.index("mode_mcp() {")]
    (tmp_path / "t.sh").write_text("""set -euo pipefail; MCP_USER=srvbot-mcp; warn() { echo "! $*"; }
runuser() { shift 3; case "$1 ${2:-}" in "test -r") [[ $CAN == *r* ]] ;; "test -w") [[ $CAN == *w* ]] ;; timeout*) echo "$DEEP" ;; esac; }
""" + fn + """for x in "read r" "read -" "full r" "full -" "full rw" "full rw /w/x.php"; do
  read -r mode CAN DEEP <<< "$x"; echo "== $x"; check_mcp_access "$mode" /w; done\n""", encoding="utf-8", newline="\n")
    r = subprocess.run([BASH, "t.sh"], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    got = dict(x.split("\n", 1) for x in r.stdout.split("== ")[1:])
    assert got["read r"] == got["full rw"] == "", r.stdout + r.stderr
    assert "на чтение. " in got["read -"] and ":rX /w" in got["read -"] and "-d -m" not in got["read -"]
    assert "нет прав на запись" in got["full r"] and ":rwX /w" in got["full r"] and "-d -m" in got["full r"]
    assert "чтение и запись" in got["full -"] and "/w/x.php" in got["full rw /w/x.php"]


HARNESS = r'''
set -euo pipefail
cd "$1"; sed -e "s#^readonly APP=.*#APP=$1/app#" -e "s#^readonly SRVCTL=.*#SRVCTL=$1/sbin/srvctl#" \
  -e "s#^readonly AUTOUPD=.*#AUTOUPD=$1/sbin/vps-autoupdate.sh#" -e "s#^readonly UNIT_DIR=.*#UNIT_DIR=$1/units#" \
  -e "s#^readonly BACKUPS=.*#BACKUPS=$1/backups#" -e "s#^readonly READY=.*#READY=$1/ready#" -e "s#^readonly BOTS_D=.*#BOTS_D=$1/bots.d#" -e "s#^readonly CONF_DIR=.*#CONF_DIR=$1/etc#" -e '/^main "\$@"/d' inst.sh > lib.sh
mkdir -p app sbin units
. ./lib.sh
chown() { :; }; systemctl() { :; }; wait_active() { BAD=(); }
install() { shift 3; [[ $1 == /var/lib/* ]] || mkdir -p "$@"; }   # install -d -m 700 …: в Windows права не меняются
python3() { "$PY" "$@"; }
yes() { "$@" || { echo "ОЖИДАЛОСЬ ДА: $*"; exit 1; }; }
no() { if "$@"; then echo "ОЖИДАЛОСЬ НЕТ: $*"; exit 1; fi; }
ver() { payload_version "$(code_dir)"; }
UNIT=units/srvbot.service
# старая версия одним файлом
echo 'VERSION = "3.3"' > app/bot.py; echo old > sbin/srvctl; echo old > sbin/vps-autoupdate.sh
yes [ "$(ver)" = 3.3 ]
step_unpack; yes payload_differs
backup_current; OLD=$LAST_BACKUP
install_payload "$WORK"; write_unit
yes [ "$(ver)" = "$NEW_VER" ]; no [ -e app/bot.py ]
yes grep -q -- '-m srvbot' $UNIT; yes grep -q "PYTHONPATH=$APP/src" $UNIT
no payload_differs
# изменение любого модуля замечается, лишний модуль не переживает обновление
echo '# x' >> app/src/srvbot/routes/ai.py; echo > app/src/srvbot/extra.py; yes payload_differs
install_payload "$WORK"; no [ -e app/src/srvbot/extra.py ]; no payload_differs
# бэкап пакета и откат на старую раскладку
sleep 1; backup_current; NEW=$LAST_BACKUP
restore_from "$OLD"
yes [ "$(ver)" = 3.3 ]; no [ -e app/src ]; yes [ "$(cat sbin/srvctl)" = old ]
yes grep -q 'app/bot.py' $UNIT; no grep -q PYTHONPATH $UNIT
# и снова вперёд, из бэкапа пакета
restore_from "$NEW"; yes [ "$(ver)" = "$NEW_VER" ]; no payload_differs
# служба бота: без USER файл прежний (боты не перезапустятся), с USER — от этого пользователя
mkdir -p bots.d opt/demo
printf 'DIR="/%s"\nUNITS="demo-bot"\nENTRY="run.sh"\n' opt/demo > bots.d/demo.conf
id() { [ "$1" != nobody-here ]; }
BOT_UNITS=()
bot_load demo; yes [ -z "$B_USER" ]
bot_load() { B_TITLE=demo B_DIR=$PWD/opt/demo B_UNITS=(demo-bot) B_ENTRY=(run.sh) B_LEGACY="" B_PRESTOP="" B_USER=$BOT_OWNER; }
own() { BOT_OWNER=$1; setup_bot_units demo; }
own ""; no grep -q '^User=' units/demo-bot.service; yes grep -qx 'Type=simple' units/demo-bot.service
yes [ "$(grep -A1 '^Type=simple' units/demo-bot.service | tail -1)" = "WorkingDirectory=$PWD/opt/demo" ]
own bot-demo; yes grep -qx 'User=bot-demo' units/demo-bot.service
rm units/demo-bot.service; own nobody-here; no [ -e units/demo-bot.service ]
# кого предложит мастер
useradd() { :; }; runuser() { return 0; }
stat() { echo "$OWNER"; }
# вопросы первой установки: отказ оставляет сервер нетронутым, ответ не переспрашивается
CHANGED=(); NEW_TIMER=0; mkdir -p etc; : > etc/config.env
yes server_setup
ask_system <<< $'n\nn' >/dev/null
no server_setup; yes grep -qx ALLOW_ADMIN=0 etc/policy; yes grep -qx PREFER_IPV4=0 etc/config.env
ask_system < /dev/null; yes grep -qx ALLOW_ADMIN=0 etc/policy
dpkg() { return 0; }; step_packages; step_ssh; no is_changed /etc/apt/apt.conf.d/20auto-upgrades
rm etc/policy; : > etc/config.env; ask_system <<< $'\n' >/dev/null || true
# таймер включается один раз: выключенный в боте не включается обновлением
systemctl() { echo "$*" >> sys.log; }
rm() { [[ "$*" == *" /etc/"* ]] || command rm "$@"; }   # настоящую систему тест не трогает
: > etc/config.env; BOT_UNITS=(); step_autoupdate; yes [ "$NEW_TIMER" = 1 ]; step_start >/dev/null; yes grep -q 'enable.*autoupdate' sys.log
: > sys.log; NEW_TIMER=0; step_autoupdate; step_start >/dev/null; no grep -q 'enable.*autoupdate' sys.log
# папка бота: новую закрываем, при обновлении не трогаем, а ту, что раздаёт веб-сервер, — никогда
sed -n '/^web_serves()/p' lib.sh | sed 's#"${WEB_CONF\[@\]}"#web#' > ws.sh; . ./ws.sh; mkdir -p web
bot_ids() { echo demo; }; B_SECRETS=""; BOT_OWNER=""; chmod() { echo "$*" >> ch.log; }
step_secrets >/dev/null; no [ -e ch.log ]
step_secrets other >/dev/null; no [ -e ch.log ]
step_secrets demo >/dev/null; yes grep -qx "700 $PWD/opt/demo" ch.log
command rm ch.log; echo "root $PWD/opt/demo-2;" > web/site; step_secrets all >/dev/null; yes grep -q '^700' ch.log
command rm ch.log; echo "root $PWD/opt/demo/static;" > web/site; step_secrets all >/dev/null 2>&1; no grep -q 700 ch.log
unset -f chmod
# служба, падающая по кругу, рабочей не считается, хотя между падениями active
eval "$(sed -n '/^wait_active() {/,/^}/p;/^restarts()/p' lib.sh)"
sleep() { :; }; echo 0 > n
systemctl() { case "$1 ${!#}" in "show loop") echo x >> n; wc -l < n ;; show*) echo 0 ;; *" dead") return 1 ;; esac; }
yes wait_active good fine; no wait_active good loop dead; yes [ "${BAD[*]}" = "loop dead" ]
# второе имя службы заменяется настоящим
systemctl() { [ "$1" != show ] || case "${!#}" in sshd.service) echo ssh.service ;; *) echo "${!#}" ;; esac; }
ask_services <<< $'sshd ssh nginx\n-' >/dev/null; yes grep -qx 'MANAGED_UNITS=ssh nginx' etc/config.env
who() { OWNER=$1; ask_bot_user "$2" demo <<< "${3:-}" >/dev/null; echo "${BOT_USER:-root}"; }
yes [ "$(who root /opt/demo)" = bot-demo ]; yes [ "$(who alice /opt/demo)" = alice ]
yes [ "$(who root /root/demo)" = root ]; yes [ "$(who root /opt)" = root ]; yes [ "$(who root /opt/demo root)" = root ]
no eval "(who root /opt/demo srvbot) 2>/dev/null"; no eval "(who root /opt someone) 2>/dev/null"
echo ALL-OK
'''


# Обновление, которое срывается на разных шагах. Библиотеки и systemd подставные, порядок шагов и откат — настоящие
BROKEN_UPDATE = HARNESS.split("# старая версия одним файлом")[0] + r'''
for f in step_config step_packages step_prefer_ipv4 init_registry step_autoupdate step_bots step_secrets step_ssh \
  visudo useradd usermod sleep show_journal; do eval "$f() { :; }"; done
install() { if [ -f "${@: -2:1}" ]; then cp "${@: -2:1}" "${!#}"; else mkdir -p "${!#}"; fi; }
id() { echo systemd-journal; }; installed() { return 0; }
eval "real_$(declare -f put_file)"; put_file() { if [[ $1 == /etc/* ]]; then cat > /dev/null; else real_put_file "$@"; fi; }
code() { mkdir -p "$1/srvbot"; echo "VERSION = \"$2\"" > "$1/srvbot/__init__.py"; echo > "$1/srvbot/__main__.py"
         echo "$2" > "$3/srvctl"; echo "$2" > "$3/vps-autoupdate.sh"; }
step_unpack() { WORK=$(mktemp -d); code "$WORK" "$NEXT" "$WORK"; NEW_VER=$NEXT; }
# библиотеки «стоят», если в venv записано их число
python3() { mkdir -p "$3/bin"; printf '#!/bin/bash\n[ ! -e "%s/nopip" ] || exit 1\necho "$LIBS" > "%s/libs"\n' "$PWD" "$3" > "$3/bin/python"; command chmod +x "$3/bin/python"
            echo "home=$3/bin" > "$3/pyvenv.cfg"; }
reqs_ok() { [ "$(cat app/.venv/libs 2>/dev/null)" = "$LIBS" ]; }
step_start() { echo start >> log; [ ! -e nostart ]; }
RESTARTS=0
systemctl() { case "$*" in *InvocationID*) echo run1 ;; *) echo "$*" >> log ;; esac; }
restarts() { if [ -e crash ]; then echo x >> crash; wc -l < crash; else echo 0; fi; }
from_bot() { [ -e bybot ]; }
state() { echo "$(ver) $(cat sbin/srvctl) $(cat app/.venv/libs)"; }
upd() { set +e; ( set -e; trap on_exit EXIT; mode_update ) > out 2>&1; RC=$?; set -e; }
was() { yes [ "$(state)" = "$1" ]; no [ -e app/.venv.new ]; no [ -e app/.venv.old ]; no [ -e backups/.part ]; no [ -e backups/.pending ]; no [ -e units/srvbot-recover.service ]; }

export LIBS=1; code app/src 1.0 sbin; mv sbin/srvctl sbin/s; mv sbin/s sbin/srvctl; mv sbin/vps-autoupdate.sh sbin/a; mv sbin/a sbin/vps-autoupdate.sh
python3 -m venv app/.venv; app/.venv/bin/python; echo run1 > ready
was "1.0 1.0 1"
export LIBS=2 NEXT=2.0
touch nopip; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"; no [ -e log ]; no [ -d backups ]; yes grep -q 'ничего не менял' out   # библиотеки не скачались: ничего не тронуто
command rm nopip
touch nostart; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"; yes grep -q 'restart srvbot' log   # не запустилась
command rm nostart
echo old > ready; echo > crash; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"; yes grep -q 'упал вскоре' out       # упала позже
command rm crash
touch bybot; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"                      # жива, но без Telegram
echo run1 > ready
step_ssh() { false; }; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"                              # любая ошибка посреди установки
step_ssh() { die "нет"; }; upd; yes [ $RC != 0 ]; was "1.0 1.0 1"
step_ssh() { kill -TERM "$BASHPID"; :; }; upd; yes [ $RC = 143 ]; was "1.0 1.0 1"          # прервали
# kill -9: on_exit не сработал, прежнюю версию возвращает служба при загрузке или следующий запуск установщика
step_ssh() { kill -9 "$BASHPID"; }; upd; yes [ "$(ver)" = 2.0 ]; yes [ -e backups/.pending ]; yes grep -q 'enable.*srvbot-recover' log
yes grep -q 'recover.sh recover' units/srvbot-recover.service
mode_recover > out 2>&1; was "1.0 1.0 1"; mode_recover | grep -q 'нет'
upd; yes [ -e backups/.pending ]; step_ssh() { false; }; upd; yes grep -q 'оборвалось' out; was "1.0 1.0 1"
step_ssh() { :; }
upd; yes [ $RC = 0 ]; was "2.0 2.0 2"; no grep -q 'venv.new' app/.venv/pyvenv.cfg          # причина ушла — повтор разрешён
upd; yes grep -q 'уже установлена' out
command rm -r app/.venv; upd; yes [ $RC = 0 ]; was "2.0 2.0 2"                             # та же версия, но библиотек нет
# обновляли руками, а сети до Telegram нет: откат не поможет, оставляем новую
command rm bybot; echo old > ready; NEXT=3.0; upd; yes [ $RC = 0 ]; was "3.0 3.0 2"; yes grep -q 'не связался' out
echo ALL-OK
'''


@pytest.mark.skipif(not BASH, reason="нужен bash")
def test_broken_update_restores_code_and_libraries(tmp_path):
    shutil.copy(ROOT / "inst.sh", tmp_path)
    (tmp_path / "h.sh").write_text(BROKEN_UPDATE, encoding="utf-8", newline="\n")
    r = subprocess.run([BASH, "h.sh", tmp_path.as_posix()], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PY": sys.executable, "PYTHONUTF8": "1"})
    out = tmp_path / "out"
    assert "ALL-OK" in r.stdout, r.stdout + r.stderr + (out.read_text(encoding="utf-8", errors="replace") if out.exists() else "")


@pytest.mark.skipif(not BASH, reason="нужен bash")
@pytest.mark.parametrize("source", ["zip", "clone"])
def test_installer_update_and_rollback(tmp_path, source):
    shutil.copy(ROOT / "inst.sh", tmp_path)
    if source == "zip":
        build.build(tmp_path / "bot.zip")
    else:
        shutil.copytree(ROOT / "src", tmp_path / "src")
        shutil.copytree(ROOT / "scripts", tmp_path / "scripts")
    (tmp_path / "h.sh").write_text(HARNESS, encoding="utf-8", newline="\n")
    r = subprocess.run([BASH, "h.sh", tmp_path.as_posix()], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env={**os.environ, "PY": sys.executable, "PYTHONUTF8": "1"})
    assert "ALL-OK" in r.stdout, r.stdout + r.stderr
