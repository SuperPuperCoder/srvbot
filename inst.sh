#!/usr/bin/env bash
# ============================================================================
#  inst.sh — установка и обновление srvbot (управление сервером через Telegram)
#  и автозапуск ботов как служб systemd.
#
#  Запусти из клона репозитория или положи рядом bot.zip:  bash inst.sh
#    • первый запуск — установка (спросит токен, ID админа и PIN);
#    • повторный     — обновление без вопросов: бэкап → замена → проверка,
#                      если srvbot не поднялся — автоматический откат.
#
#  Команды:
#    bash inst.sh                 установить или обновить (сам поймёт, что нужно)
#    bash inst.sh update [--force] только обновить (--force — даже если версия та же)
#    bash inst.sh rollback        вернуть предыдущую версию srvbot
#    bash inst.sh status          версия, службы, боты
#    bash inst.sh add             подключить ещё одного бота (автозапуск, деплой, обновления)
#    bash inst.sh remove <id>     отключить бота от srvbot (папку бота не трогает)
#    bash inst.sh reconfigure     заново ввести токен и ID админа
#    bash inst.sh pin             сменить PIN
#    bash inst.sh services        выбрать свои службы и порт веб-панели
#    bash inst.sh ai [off]        по желанию: чат с нейросетью (адрес API, ключ, модель)
#    bash inst.sh mcp [off]       по желанию: доступ ИИ к серверу (только чтение или полный, без root)
#    bash inst.sh ipv4 on|off     весь сервер предпочитает IPv4 (по умолчанию on)
#    bash inst.sh uninstall       удалить srvbot
#
#  Боты описаны в /etc/srvbot/bots.d/<id>.conf — по файлу на бота. Их читают
#  inst.sh, srvctl (деплой, белый список служб), автообновление и сам бот,
#  так что новый бот подключается одним файлом (или командой add).
# ============================================================================
set -euo pipefail
umask 022
export LC_ALL=C.UTF-8 DEBIAN_FRONTEND=noninteractive

# ---------------------------------------------------------------- настройки
readonly APP=/opt/srvbot                       # код бота (владелец root)
readonly CONF_DIR=/etc/srvbot
readonly CONF=$CONF_DIR/config.env             # токен и т.п. (600, читает только systemd)
readonly POLICY=$CONF_DIR/policy               # ALLOW_ADMIN=1/0
readonly BOTS_D=$CONF_DIR/bots.d               # реестр ботов
readonly BACKUPS=/var/backups/srvbot           # прошлые версии srvbot
readonly KEEP_BACKUPS=3
readonly PENDING=$BACKUPS/.pending            # есть, пока идёт замена версии; внутри — бэкап, на который вернуться
readonly SRVCTL=/usr/local/sbin/srvctl
readonly MCP_USER=srvbot-mcp                  # от его имени ИИ смотрит сервер: без sudo и без секретов бота
readonly SSH_CONF=/etc/ssh/sshd_config.d/00-srvkit-hardening.conf
readonly WEB_CONF=(/etc/nginx /etc/apache2 /etc/caddy)
readonly MCP_BIN=/usr/local/bin/srvbot-mcp
readonly MCP_CONF=$CONF_DIR/mcp.env
readonly MCP_SUDO=/etc/sudoers.d/srvbot-mcp
readonly AUTOUPD=/usr/local/sbin/vps-autoupdate.sh
readonly READY=/var/lib/srvbot/ready          # бот пишет сюда номер своего запуска, когда проработал минуту и связался с Telegram
readonly UNIT_DIR=/etc/systemd/system
readonly GAI_CONF=/etc/gai.conf
readonly GAI_LINE='precedence ::ffff:0:0/96  100'   # IPv4-адреса — с наивысшим приоритетом
readonly GAI_MARK='# srvkit: предпочитать IPv4'
readonly PY_REQS=("pyTelegramBotAPI==4.37.0" "psutil==7.2.2")
readonly PY_AI=("anthropic==2.25.0")           # нужна только разделу «ИИ»: без неё бот работает
readonly AI_MODEL_DEFAULT=claude-sonnet-5-5
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly HERE

# Ограничения для служб ботов (их код srvbot не контролирует)
readonly HARDEN='NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes'

# ---------------------------------------------------------------- вывод
ok()   { printf '\033[1;32m✔\033[0m %s\n' "$*"; }
step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m⚠ %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m✖ %s\033[0m\n' "$*" >&2; exit 1; }
ask_yes() { local a; read -rp "$1 [Y/n] " a; [[ ${a:-y} =~ ^[YyДд]$ ]]; }

# ---------------------------------------------------------------- общие помощники
BAD=()         # службы, которые не заработали: заполняет wait_active
CHANGED=()     # файлы, которые реально изменились за этот запуск
NEW_TIMER=0    # 1 — таймер автообновления создан в этот запуск
WORK=""        # временная папка с распакованным bot.zip

UPDATING=0     # 1 — идёт замена версии: чем бы ни кончился скрипт, кроме успеха, вернуть прежнюю

on_exit() {
  local rc=$?
  trap - EXIT; trap '' INT TERM HUP   # откат прерывать нельзя
  if [ "$UPDATING" = 1 ]; then
    warn "Обновление не удалось — возвращаю прежнюю версию из $LAST_BACKUP"
    ( restore_from "$LAST_BACKUP" ) || warn "откат не удался. Вручную: bash inst.sh rollback"
    [ "$rc" != 0 ] || rc=1
  fi
  [ -z "$WORK" ] || rm -rf "$WORK"
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 130' INT; trap 'exit 143' TERM HUP

# put_file_from_pipe — то же, что put_file, но для вызова в конвейере (cmd | put_file_from_pipe):
# конвейер идёт в подоболочке, поэтому CHANGED здесь не обновляется — только запись файла.
put_file_from_pipe() { put_file "$@"; }

# get_conf KEY DEFAULT — значение из config.env
get_conf() {
  local v
  v=$(sed -n "s/^$1=//p" "$CONF" 2>/dev/null | tail -1)
  echo "${v:-$2}"
}

is_changed() { local f; for f in "${CHANGED[@]}"; do [ "$f" = "$1" ] && return 0; done; return 1; }

# put_file <куда> <права> — содержимое из stdin. Пишет атомарно и только если
# содержимое отличается: лишних перезапусков и daemon-reload не будет.
put_file() {
  local dst=$1 mode=$2 tmp
  tmp=$(mktemp "$(dirname "$dst")/.inst.XXXXXX")
  cat > "$tmp"
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then
    rm -f "$tmp"; chmod "$mode" "$dst"
  else
    chmod "$mode" "$tmp"; chown root:root "$tmp"; mv -f "$tmp" "$dst"
    CHANGED+=("$dst")
  fi
}

# Службы работают, если все active и за 10 секунд ни одна не перезапустилась: та, что падает по кругу, между
# падениями тоже active. Не поднявшимся даём вторую попытку. BAD — те, что так и не заработали
wait_active() {
  local u i try before
  BAD=("$@")
  for try in первая вторая; do
    for ((i = 0; i < 15; i++)); do systemctl is-active -q "${BAD[@]}" && break; sleep 1; done
    set -- "${BAD[@]}"; BAD=()
    before=$(restarts "$@"); sleep 10
    for u; do
      # is-active с несколькими именами доволен и одной живой службой, поэтому решает эта проверка
      systemctl is-active -q "$u" && grep -qxF "$(restarts "$u")" <<< "$before" || BAD+=("$u")
    done
    [ ${#BAD[@]} -gt 0 ] || return 0
    [ "$try" = вторая ] || echo "   ещё не заработали: ${BAD[*]}, жду"
  done
  return 1
}
# Новая версия принята, когда сама это подтвердит. Без связи с Telegram возвращаем прежнюю, только если обновляли из бота:
# тогда связь точно была. При обновлении руками причина может быть в сети, и откат не поможет
wait_ready() {
  local i id before
  echo "   жду минуту: не упадёт ли новая версия и ответит ли ей Telegram"
  before=$(restarts srvbot)
  for ((i = 0; i < 50; i++)); do
    id=$(systemctl show -p InvocationID --value srvbot)
    if [ -n "$id" ] && [ "$(cat "$READY" 2>/dev/null)" = "$id" ]; then ok "srvbot проработал минуту, связь с Telegram есть"; return 0; fi
    if [ "$(restarts srvbot)" != "$before" ]; then warn "srvbot упал вскоре после запуска:"; show_journal srvbot; return 1; fi
    sleep 3
  done
  if from_bot; then warn "новая версия не связалась с Telegram:"; show_journal srvbot; return 1; fi
  warn "srvbot работает, но с Telegram пока не связался. Проверь сеть: journalctl -u srvbot -n 30"
}
from_bot() { grep -qs 'srvbot-selfupdate' /proc/self/cgroup; }
restarts() { local u; for u; do echo "$u $(systemctl show -p NRestarts --value "$u")"; done; }

show_journal() { journalctl -u "$1" -n "${2:-15}" --no-pager -o cat 2>/dev/null | sed 's/^/    /'; }

# Код бота лежит в папке либо пакетом srvbot/ (версия 4+), либо одним bot.py (до 4.0).
# Обе раскладки нужны, чтобы обновиться со старой версии и суметь откатиться на неё.
code_dir() { if [ -d "$APP/src/srvbot" ]; then echo "$APP/src"; else echo "$APP"; fi; }

payload_version() {   # $1 — папка с кодом
  local f=$1/bot.py
  [ -d "$1/srvbot" ] && f=$1/srvbot/__init__.py
  sed -n 's/^VERSION = "\(.*\)"/\1/p' "$f" 2>/dev/null | head -1
}

same_code() {   # $1, $2 — папки с кодом
  if [ -d "$1/srvbot" ] && [ -d "$2/srvbot" ]; then diff -rq -x __pycache__ "$1/srvbot" "$2/srvbot" >/dev/null 2>&1
  elif [ -d "$1/srvbot" ] || [ -d "$2/srvbot" ]; then return 1
  else cmp -s "$1/bot.py" "$2/bot.py"; fi
}

has_code() { [ -f "$1/srvbot/__main__.py" ] || [ -f "$1/bot.py" ]; }

installed() { [ -f "$CONF" ] && has_code "$(code_dir)"; }

# Процессы, запущенные из папки $1 и подходящие под шаблон $2
pids_in() {
  local p
  for p in $(pgrep -f -- "$2" || true); do
    [ "$(readlink "/proc/$p/cwd" 2>/dev/null)" = "$1" ] && echo "$p"
  done
  return 0
}

# Находит venv бота: в папке, по окружению или памяти работающего процесса
find_venv() {
  local dir=$1 pattern=${2:-} v p ve sp
  for v in "$dir/.venv" "$dir/venv" "$dir/env"; do [ -x "$v/bin/python" ] && { echo "$v"; return 0; }; done
  if [ -n "$pattern" ]; then
    for p in $(pids_in "$dir" "$pattern"); do
      ve=$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | sed -n 's/^VIRTUAL_ENV=//p')
      [ -n "$ve" ] && [ -x "$ve/bin/python" ] && { echo "$ve"; return 0; }
      sp=$(grep -o '/[^ ]*/site-packages' "/proc/$p/maps" 2>/dev/null | grep -v '^/usr/lib' | head -1 || true)
      [ -n "$sp" ] && [ -x "${sp%/lib/python*}/bin/python" ] && { echo "${sp%/lib/python*}"; return 0; }
    done
  fi
  for v in "$dir"/*/bin/python "$dir"/.[!.]*/bin/python; do
    [ -x "$v" ] && { dirname "$(dirname "$v")"; return 0; }
  done
  return 1
}

# ---------------------------------------------------------------- реестр ботов
# Формат /etc/srvbot/bots.d/<id>.conf — строки KEY="значение". Файл только
# разбирается (не выполняется), каждое поле проверяется.
readonly BOT_KEYS='TITLE|DIR|UNITS|ENTRY|CHECK|SECRETS|LIB|RESTART|LEGACY|PRESTOP|USER'

bot_ids() { local f; for f in "$BOTS_D"/*.conf; do [ -f "$f" ] && basename "$f" .conf; done; return 0; }

# bot_load <id> → переменные B_TITLE, B_DIR, B_UNITS (массив), B_ENTRY (массив), …
bot_load() {
  local id=$1 f="$BOTS_D/$1.conf" line rx="^($BOT_KEYS)=\"([^\"]*)\"" u e
  [[ $id =~ ^[a-z0-9_-]{1,16}$ && -f $f ]] || return 1
  # shellcheck disable=SC2034  # лишние поля читают srvctl и автообновление
  local TITLE="" DIR="" UNITS="" ENTRY="" CHECK="" SECRETS="" LIB="" RESTART="" LEGACY="" PRESTOP="" USER=""
  while IFS= read -r line || [ -n "$line" ]; do
    [[ $line =~ $rx ]] && printf -v "${BASH_REMATCH[1]}" '%s' "${BASH_REMATCH[2]}"
  done < "$f"
  [[ $DIR =~ ^/[A-Za-z0-9._/-]+$ && $DIR != *..* ]] || { warn "$id: недопустимая DIR"; return 1; }
  [[ -z $USER || $USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || { warn "$id: недопустимый USER"; return 1; }
  if [ "$USER" = root ]; then USER=""; fi
  read -ra B_UNITS <<< "$UNITS"
  read -ra B_ENTRY <<< "$ENTRY"
  [ ${#B_UNITS[@]} -gt 0 ] || { warn "$id: пустой UNITS"; return 1; }
  for u in "${B_UNITS[@]}"; do [[ $u =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || { warn "$id: имя службы $u"; return 1; }; done
  for e in "${B_ENTRY[@]}"; do [[ $e =~ ^[A-Za-z0-9._/-]+$ && $e != *..* ]] || { warn "$id: ENTRY $e"; return 1; }; done
  B_TITLE=${TITLE:-$id} B_DIR=$DIR B_SECRETS=$SECRETS B_LEGACY=$LEGACY B_PRESTOP=$PRESTOP B_USER=$USER
  B_TITLE=${B_TITLE//%/}   # % в Description — спецсимвол systemd
}

# Реестр сначала пустой: своих ботов пользователь подключает сам (bash inst.sh add)
init_registry() {
  install -d -m 755 -o root -g root "$BOTS_D"
  write_bots_readme
}

write_bots_readme() {
  put_file "$BOTS_D/README" 644 <<'EOF'
Реестр ботов srvbot: один файл <id>.conf на бота (id: a-z 0-9 _ -, до 16 символов).
После правки:  bash inst.sh update --force   (или: bash inst.sh add — мастер)

TITLE    имя для кнопок бота
DIR      папка бота (абсолютный путь)
UNITS    службы systemd через пробел; вторая и следующие стартуют после первой
ENTRY    чем запускать каждую службу (по порядку UNITS): *.py — через venv бота,
         *.sh — через bash, иначе — как исполняемый файл. Пусто — службы уже
         созданы вручную, inst.sh их не трогает
CHECK    файлы/папки, по которым деплой узнаёт архив этого бота (хотя бы один)
SECRETS  файлы с токенами и базы (относительно DIR) — права 600, аудит; деплой и откат их не заменяют
         (кроме *.py). Базы *.db, *.sqlite*, .env, data/ и config/*.json защищены и без этого
USER     от какого пользователя работает бот; пусто — root. Папка DIR должна принадлежать ему:
         chown -R имя: папка. В /root такому пользователю не попасть, бота нужно держать, например, в /opt
LIB      "пакет:модуль" — автообновление не меняет версию пакета и проверяет импорт
RESTART  какие службы перезапускать после обновления библиотек (по умолчанию все)
LEGACY   шаблон процесса, запущенного вручную (tmux) — остановится при установке
PRESTOP  скрипт в DIR с аргументами для остановки старого запуска, напр. "install.sh stop"
EOF
}

# ================================================================ шаги
# Менять ли сам сервер (SSH, обновления, IPv4). До 4.3.2 не спрашивали, поэтому нет ответа — значит да
server_setup() { [ "$(get_conf SETUP_SERVER 1)" = 1 ]; }

# Вопросы первой установки. Прошлые ответы (config.env и policy остаются после uninstall) не переспрашиваем
ask_system() {
  if ! grep -q '^SETUP_SERVER=' "$CONF"; then
    step "Настройка сервера"
    echo "Могу заодно настроить сам сервер:"
    echo "  • ежедневные патчи безопасности и обновление по расписанию (вс 04:30)"
    echo "  • SSH: MaxAuthTries 3 и X11Forwarding no"
    echo "  • IPv4 важнее IPv6, чтобы Telegram не подвисал"
    if ask_yes "Сделать?"; then set_conf SETUP_SERVER 1
    else set_conf SETUP_SERVER 0; set_conf PREFER_IPV4 0; ok "сервер не трогаю, ставлю только бота"; fi
  fi
  [ ! -f "$POLICY" ] || return 0
  step "Права бота"
  echo "Терминал, файлы, фаервол, Docker, деплой и любые службы дают через бота полный root (после PIN)."
  echo "Без них останутся статус, логи, уведомления и управление выбранными службами."
  if ask_yes "Разрешить?"; then write_policy 1; else write_policy 0; fi
}

write_policy() {   # $1 — 1 или 0
  put_file "$POLICY" 644 <<EOF
# ALLOW_ADMIN=1 — из бота (после PIN) доступны терминал, файлы, фаервол, Docker, деплой, kill
#                 и управление любыми службами.
# ALLOW_ADMIN=0 — всё это запрещено на уровне srvctl: даже взломанный бот не получит root.
ALLOW_ADMIN=$1
EOF
}

step_packages() {
  local need=()
  dpkg -s python3-venv >/dev/null 2>&1 || need+=(python3-venv)
  if server_setup; then dpkg -s unattended-upgrades >/dev/null 2>&1 || need+=(unattended-upgrades); fi
  if [ ${#need[@]} -gt 0 ]; then
    step "Пакеты: ${need[*]}"
    apt-get update -qq
    apt-get install -y -qq "${need[@]}" >/dev/null
  fi
  server_setup || return 0
  put_file /etc/apt/apt.conf.d/20auto-upgrades 644 <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
  systemctl is-enabled -q unattended-upgrades 2>/dev/null || systemctl enable -q --now unattended-upgrades
  ok "ежедневные патчи безопасности включены"
}

# Берёт код из bot.zip, а если его нет — из клона репозитория, и проверяет содержимое
step_unpack() {
  local src=$HERE/bot.zip
  [ -f "$src" ] || src=$HERE
  [ -f "$src" ] || [ -f "$src/src/srvbot/__main__.py" ] || die "рядом с inst.sh нет ни bot.zip, ни папки src/srvbot"
  WORK=$(mktemp -d)
  python3 - "$src" "$WORK" <<'PY' || die "код бота повреждён или подозрителен"
import ast, os, re, sys, zipfile
src, dst = sys.argv[1:]
TOOLS = {"scripts/srvctl": "srvctl", "scripts/vps-autoupdate.sh": "vps-autoupdate.sh"}
MODULE = re.compile(r"src/(srvbot/(?:[a-z_][a-z0-9_]*/)*[a-z_][a-z0-9_]*\.py)")
LIMIT = 5 * 1024 * 1024
def target(name):
    m = MODULE.fullmatch(name)
    return m[1] if m else TOOLS.get(name)
files = {}
if os.path.isfile(src):
    z = zipfile.ZipFile(src)
    for i in z.infolist():
        t = target(i.filename)      # всё, чего нет в списке, пропускаем: чужих путей быть не может
        if t:
            if i.file_size > LIMIT:
                sys.exit("слишком большой файл: " + i.filename)
            files[t] = z.read(i)
else:
    for top in ("src/srvbot", "scripts"):
        for d, _, names in os.walk(os.path.join(src, top)):
            for n in names:
                p = os.path.join(d, n)
                t = target(os.path.relpath(p, src).replace(os.sep, "/"))
                if t and not os.path.islink(p):
                    with open(p, "rb") as f:
                        files[t] = f.read(LIMIT)
missing = [n for n in ("srvbot/__init__.py", "srvbot/__main__.py", *TOOLS.values()) if n not in files]
if missing:
    sys.exit("нет файлов: " + ", ".join(missing))
for name, data in files.items():
    data = data.replace(b"\r\n", b"\n")
    if name.endswith(".py"):
        ast.parse(data.decode("utf-8"), name)
    p = os.path.join(dst, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
PY
  bash -n "$WORK/srvctl" && bash -n "$WORK/vps-autoupdate.sh" || die "скрипты не проходят проверку синтаксиса"
  NEW_VER=$(payload_version "$WORK")
  ok "код проверен (версия ${NEW_VER:-?}, источник: $src)"
}

payload_differs() {
  same_code "$WORK" "$(code_dir)" && cmp -s "$WORK/srvctl" "$SRVCTL" \
    && cmp -s "$WORK/vps-autoupdate.sh" "$AUTOUPD" && return 1
  return 0
}

# --- Telegram API (токен через окружение — не виден в списке процессов)
tg() {
  BOT_TOKEN="$TOKEN" python3 - "$@" <<'PY'
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
T = os.environ["BOT_TOKEN"]
def call(method, **p):
    data = urllib.parse.urlencode(p).encode() if p else None
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{T}/{method}", data=data, timeout=40) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {"ok": False}
    except Exception:
        return {"ok": False}
clean = lambda s: re.sub(r"[^\w @.\-]", "", s or "")[:40]   # без управляющих символов в терминал
if sys.argv[1] == "me":
    r = call("getMe")
    print(clean(r["result"]["username"]) if r.get("ok") else "")
    sys.exit(0 if r.get("ok") else 1)
if sys.argv[1] == "detect":
    call("deleteWebhook")
    r = call("getUpdates", offset=-1)
    off = r["result"][-1]["update_id"] + 1 if r.get("ok") and r.get("result") else 0
    end = time.time() + 180
    while time.time() < end:
        r = call("getUpdates", offset=off, timeout=25, allowed_updates='["message"]')
        for u in r.get("result", []):
            off = u["update_id"] + 1
            m = u.get("message") or {}
            if m.get("chat", {}).get("type") == "private":
                f = m["from"]
                call("getUpdates", offset=off)
                print(f'{int(f["id"])}\t{clean(f.get("first_name"))} @{clean(f.get("username")) or "-"}')
                sys.exit(0)
    sys.exit(1)
PY
}

ask_token() {
  local secret_files=() id
  for id in $(bot_ids); do
    bot_load "$id" || continue
    for f in $B_SECRETS; do secret_files+=("$B_DIR/$f"); done
  done
  echo "Создай НОВОГО бота у @BotFather (/newbot) — не используй токен своих ботов."
  while :; do
    read -rsp "Токен (ввод скрыт): " TOKEN; echo
    TOKEN=$(printf '%s' "$TOKEN" | tr -d '[:space:]')
    [[ $TOKEN =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]] || { warn "Это не похоже на токен"; continue; }
    if [ ${#secret_files[@]} -gt 0 ] && grep -qsF -- "$TOKEN" "${secret_files[@]}"; then
      warn "Это токен одного из твоих ботов. Нужен отдельный бот для управления."; continue
    fi
    if BOTNAME=$(tg me); then ok "Бот найден: @$BOTNAME"; return 0; fi
    warn "Telegram не принял токен (или нет связи с api.telegram.org)"
  done
}

ask_admin() {
  local res
  read -rp "Твой Telegram ID (Enter — определить автоматически): " ADMIN
  ADMIN=$(printf '%s' "$ADMIN" | tr -d '[:space:]')
  if [ -z "$ADMIN" ]; then
    echo "Открой в Telegram @$BOTNAME и отправь ему /start. Жду до 3 минут…"
    res=$(tg detect) || die "сообщение не пришло. Запусти inst.sh ещё раз."
    ADMIN=${res%%$'\t'*}
    ask_yes "Написал: ${res#*$'\t'} (id $ADMIN). Это ты?" \
      || die "отменено. Введи ID вручную (узнать: @userinfobot)."
  fi
  [[ $ADMIN =~ ^[0-9]{3,15}$ ]] || die "ID должен быть числом"
}

set_pin() {
  local pin pin2 h
  echo "PIN нужен для терминала, файлов, фаервола, Docker, деплоя и управления любыми службами."
  while :; do
    read -rsp "Придумай PIN (от 6 символов, Enter — сгенерирую): " pin; echo
    if [ -z "$pin" ]; then
      pin=$(python3 -c 'import secrets; print("".join(secrets.choice("0123456789") for _ in range(8)))')
      printf '\033[1;33m   Твой PIN: %s — сохрани в менеджер паролей, больше я его не покажу.\033[0m\n' "$pin"
      break
    fi
    [ ${#pin} -ge 6 ] || { warn "Слишком короткий"; continue; }
    read -rsp "Повтори PIN: " pin2; echo
    [ "$pin" = "$pin2" ] && break
    warn "Не совпадают, ещё раз"
  done
  h=$(PIN="$pin" python3 -c 'import os,hashlib,secrets; s=secrets.token_bytes(16); print("scrypt:"+s.hex()+":"+hashlib.scrypt(os.environ["PIN"].encode(),salt=s,n=2**14,r=8,p=1,dklen=32).hex())')
  unset pin pin2
  set_conf TERMINAL_PIN_HASH "$h"
  ok "PIN сохранён (в конфиге только хеш)"
}

# set_conf KEY VALUE — меняет или добавляет строку в config.env (значение без переводов строк)
set_conf() {
  local tmp
  [[ $1 =~ ^[A-Z][A-Z0-9_]*$ && $2 != *$'\n'* ]] || die "set_conf: недопустимые данные"
  tmp=$(mktemp "$CONF_DIR/.conf.XXXXXX")
  grep -v "^$1=" "$CONF" > "$tmp" 2>/dev/null || true
  printf '%s=%s\n' "$1" "$2" >> "$tmp"
  chmod 600 "$tmp"; mv -f "$tmp" "$CONF"
}

step_config() {   # $1 = new — спросить токен/админа заново
  # 755: бот работает без root и читает отсюда реестр. Секреты защищены своими правами (config.env — 600)
  install -d -m 755 -o root -g root "$CONF_DIR"
  if [ "${1:-}" = new ] || ! grep -q '^BOT_TOKEN=' "$CONF" 2>/dev/null; then
    [ -t 0 ] || die "для настройки нужен интерактивный терминал"
    step "Токен бота";    ask_token
    step "Администратор"; ask_admin
    [ -f "$CONF" ] || ( umask 077; echo "# srvbot — читает только systemd (root)" > "$CONF" )
    set_conf BOT_TOKEN "$TOKEN"; unset TOKEN
    set_conf ADMIN_IDS "$ADMIN"
    ok "Настройки сохранены в $CONF (права 600)"
  fi
  # значения по умолчанию для новых настроек (существующие не трогаем)
  local kv
  for kv in REPORT_TIME=09:00 DISK_ALERT=90 MEM_ALERT=90 NOTIFY_SSH=1; do
    grep -q "^${kv%%=*}=" "$CONF" || set_conf "${kv%%=*}" "${kv#*=}"
  done
  chmod 600 "$CONF"
  if ! grep -q '^TERMINAL_PIN_HASH=' "$CONF"; then
    [ -t 0 ] || die "для настройки PIN нужен интерактивный терминал"
    step "PIN"; set_pin
  fi
  if ! grep -q '^MANAGED_UNITS=' "$CONF"; then   # спрашиваем один раз, дальше — bash inst.sh services
    if [ -t 0 ]; then step "Службы"; ask_services; else set_conf MANAGED_UNITS ""; fi
  fi
}

# Бэкап текущей версии srvbot (код, srvctl, vps-autoupdate.sh)
backup_current() {
  local dst cur name
  cur=$(code_dir)
  has_code "$cur" || return 0
  rm -rf "$BACKUPS/.part"
  dst=$BACKUPS/.part   # готовое имя — только целой копии: на обрывок откатываться нельзя
  install -d -m 700 "$BACKUPS" "$dst"
  if [ -d "$cur/srvbot" ]; then cp -Rp "$cur/srvbot" "$dst/"; else cp -p "$cur/bot.py" "$dst/"; fi
  cp -p "$SRVCTL" "$dst/" 2>/dev/null || true
  cp -p "$AUTOUPD" "$dst/" 2>/dev/null || true
  if [ -d "$APP/.venv" ]; then   # библиотеки — вместе с кодом: при откате сети может не быть. Жёсткие ссылки места не занимают
    cp -al "$APP/.venv" "$dst/venv" 2>/dev/null || { rm -rf "$dst/venv"; cp -a "$APP/.venv" "$dst/venv"; }
  fi
  while name=$BACKUPS/$(date +%Y%m%d-%H%M%S); [ -e "$name" ]; do sleep 1; done   # два бэкапа в одну секунду
  mv "$dst" "$name"; dst=$name
  ls -1d "$BACKUPS"/*/ 2>/dev/null | sort | head -n -"$KEEP_BACKUPS" | xargs -r rm -rf
  LAST_BACKUP=$dst
  ok "бэкап прошлой версии: $dst"
}

install_payload() {   # $1 — папка с кодом, srvctl и vps-autoupdate.sh
  if [ -d "$1/srvbot" ]; then
    if ! same_code "$1" "$APP/src"; then
      # собираем рядом и подменяем папку целиком: удалённые модули не останутся от старой версии
      rm -rf "$APP/src.new" "$APP/src.old"
      mkdir -p "$APP/src.new"
      cp -R "$1/srvbot" "$APP/src.new/"
      chown -R root:root "$APP/src.new"
      chmod -R u=rwX,go=rX "$APP/src.new"
      if [ -d "$APP/src" ]; then mv "$APP/src" "$APP/src.old"; fi
      mv "$APP/src.new" "$APP/src"
      rm -rf "$APP/src.old"
      CHANGED+=("$APP/src")
    fi
    rm -f "$APP/bot.py"
  else
    put_file "$APP/bot.py" 644 < "$1/bot.py"
    rm -rf "$APP/src"
  fi
  put_file "$SRVCTL" 755 < "$1/srvctl"
  put_file "$AUTOUPD" 700 < "$1/vps-autoupdate.sh"
}

# Служба srvbot. Команда запуска зависит от раскладки кода, поэтому вызывается и при откате.
write_unit() {
  local run="$APP/.venv/bin/python $APP/bot.py" path=""
  if [ -d "$APP/src/srvbot" ]; then
    run="$APP/.venv/bin/python -m srvbot"
    path="Environment=PYTHONPATH=$APP/src"
  fi
  put_file "$UNIT_DIR/srvbot.service" 644 <<EOF
[Unit]
Description=srvbot — управление сервером через Telegram
After=network-online.target
Wants=network-online.target

[Service]
User=srvbot
Group=srvbot
SupplementaryGroups=systemd-journal
EnvironmentFile=$CONF
WorkingDirectory=$APP
ExecStart=$run
Environment=PYTHONUNBUFFERED=1
$path
StateDirectory=srvbot
StateDirectoryMode=0700
Restart=always
RestartSec=5
# изоляция (NoNewPrivileges не ставим — он запретил бы sudo для srvctl)
PrivateTmp=yes
ProtectSystem=full
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF
}

# Проверяет, что в venv стоят нужные версии: reqs_ok "пакет==версия" …
# Страховка от kill -9 и отключения питания: тут on_exit не сработает. Пока идёт замена версии, в системе есть служба,
# которая при загрузке вернёт прежнюю. Закончили — убираем её
guard_on() {
  install -m 700 "${BASH_SOURCE[0]}" "$BACKUPS/.recover.sh"
  cat > "$UNIT_DIR/srvbot-recover.service" <<EOF
[Unit]
Description=Возврат прежней версии srvbot после оборванного обновления
ConditionPathExists=$PENDING

[Service]
Type=oneshot
ExecStart=/bin/bash $BACKUPS/.recover.sh recover
TimeoutStartSec=10min

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable -q srvbot-recover.service
  echo "$LAST_BACKUP" > "$PENDING"
  sync -f "$PENDING"   # бэкап и отметка должны пережить отключение питания
}
guard_off() {
  rm -f "$PENDING"
  [ -e "$UNIT_DIR/srvbot-recover.service" ] || return 0
  systemctl disable -q srvbot-recover.service 2>/dev/null || true
  rm -f "$UNIT_DIR/srvbot-recover.service" "$BACKUPS/.recover.sh"
  systemctl daemon-reload
}
mode_recover() {
  [ -f "$PENDING" ] || { ok "оборванных обновлений нет"; return 0; }
  warn "Прошлое обновление оборвалось — возвращаю прежнюю версию"
  restore_from "$(cat "$PENDING")"
}

# Стоят ли нужные версии. С REQS_MIN=1 годятся и более новые: их ставит автообновление
reqs_ok() {
  "$APP/.venv/bin/python" - "$@" <<'PY' 2>/dev/null
import importlib.metadata as md, os, re, sys
def key(v):
    return [int(x) for x in re.findall(r"\d+", v)]
for r in sys.argv[1:]:
    name, _, ver = r.partition("==")
    have = md.version(name)
    if have != ver and not (os.environ.get("REQS_MIN") and key(have) >= key(ver)):
        sys.exit(1)
PY
}

# Библиотека ставится, только если пользователь подключил ИИ
install_ai_lib() {
  reqs_ok "${PY_AI[@]}" && return 0
  if "$APP/.venv/bin/python" -m pip install -q --disable-pip-version-check "${PY_AI[@]}"; then CHANGED+=(venv)
  else warn "библиотека для ИИ не установилась — остальные разделы бота работают"; fi
}

libs_ok() {
  reqs_ok "${PY_REQS[@]}" || return 1
  [ -z "$(get_conf AI_API_KEY "")" ] || reqs_ok "${PY_AI[@]}"
}

# Собирает библиотеки рядом с рабочими. Не скачались — выходим, пока на сервере ничего не изменилось
prepare_venv() {
  local new=$APP/.venv.new had_ai=0
  rm -rf "$new"
  if libs_ok; then return 0; fi
  step "Библиотеки"
  install -d -m 755 -o root -g root "$APP"
  if ! { python3 -m venv "$new" && "$new/bin/python" -m pip install -q --disable-pip-version-check -U pip "${PY_REQS[@]}"; }; then
    rm -rf "$new"; die "библиотеки не установились. Код и библиотеки прежние, ничего не менял"
  fi
  if [ -n "$(get_conf AI_API_KEY "")" ] && ! "$new/bin/python" -m pip install -q --disable-pip-version-check "${PY_AI[@]}"; then
    "$APP/.venv/bin/python" -c 'import anthropic' 2>/dev/null && had_ai=1
    if [ "$had_ai" = 1 ]; then rm -rf "$new"; die "библиотека для ИИ не установилась. Код и библиотеки прежние, ничего не менял"; fi
    warn "библиотека для ИИ не установилась — остальные разделы бота работают"
  fi
}

use_new_venv() {   # ставит подготовленные библиотеки на место рабочих
  local new=$APP/.venv.new
  [ -d "$new" ] || return 0
  # в скриптах вроде bin/pip записан полный путь к папке
  { grep -rlIF -- "$new" "$new/bin" "$new/pyvenv.cfg" || true; } | xargs -r sed -i "s#$new#$APP/.venv#g"
  rm -rf "$APP/.venv.old"
  if [ -d "$APP/.venv" ]; then mv "$APP/.venv" "$APP/.venv.old"; fi
  mv "$new" "$APP/.venv"
  rm -rf "$APP/.venv.old"
  CHANGED+=(venv)
}

step_srvbot() {
  step "srvbot"
  id srvbot >/dev/null 2>&1 || useradd --system --no-create-home --home-dir "$APP" --shell /usr/sbin/nologin srvbot
  grep -qw systemd-journal <<< "$(id -nG srvbot)" || usermod -aG systemd-journal srvbot
  install -d -m 755 -o root -g root "$APP"
  use_new_venv
  install_payload "$WORK"
  chown -R root:root "$APP"

  local sudo_tmp
  sudo_tmp=$(mktemp)
  echo "srvbot ALL=(root) NOPASSWD: $SRVCTL" > "$sudo_tmp"
  visudo -cqf "$sudo_tmp" || die "ошибка в правиле sudo"
  put_file /etc/sudoers.d/srvbot 440 < "$sudo_tmp"
  rm -f "$sudo_tmp"

  write_unit
  ok "код в $APP (владелец root), root — только через srvctl"
}

step_autoupdate() {
  install -d -m 755 /var/lib/vps-autoupdate
  put_file "$UNIT_DIR/vps-autoupdate.service" 644 <<EOF
[Unit]
Description=Обновление Ubuntu и библиотек ботов
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$AUTOUPD
TimeoutStartSec=1h
Nice=10
IOSchedulingClass=idle
EOF
  # включаем только при первой установке: выключенное в боте обновление не должно включиться само
  [ -f "$UNIT_DIR/vps-autoupdate.timer" ] || NEW_TIMER=1
  # время меняется из бота через drop-in override.conf, этот файл — значение по умолчанию
  put_file "$UNIT_DIR/vps-autoupdate.timer" 644 <<'EOF'
[Unit]
Description=Обновление сервера по расписанию

[Timer]
OnCalendar=Sun *-*-* 04:30
RandomizedDelaySec=10m
Persistent=true

[Install]
WantedBy=timers.target
EOF
  rm -f /etc/cron.d/vps-autoupdate
}

# Строка ExecStart для точки входа бота
exec_line() {   # $1 папка, $2 entry, $3 venv
  case $2 in
    *.py) [ -n "$3" ] || return 1; echo "$3/bin/python $2" ;;
    *.sh) echo "/bin/bash $1/$2" ;;
    *)    echo "$1/$2" ;;
  esac
}

# Создаёт/обновляет службы одного бота. $2=install — можно останавливать старый ручной запуск.
setup_bot_units() {
  local id=$1 mode=${2:-update} i u e venv="" execl extra pre
  bot_load "$id" || { warn "$id: конфиг пропущен"; return 0; }
  [ -d "$B_DIR" ] || { warn "$B_TITLE: нет папки $B_DIR"; return 0; }
  [ ${#B_ENTRY[@]} -gt 0 ] || { ok "$B_TITLE: службы ведёшь сам (ENTRY пуст)"; return 0; }
  [ ${#B_ENTRY[@]} -eq ${#B_UNITS[@]} ] || { warn "$B_TITLE: ENTRY и UNITS разной длины"; return 0; }

  [ -z "$B_USER" ] || id "$B_USER" >/dev/null 2>&1 || { warn "$B_TITLE: нет пользователя $B_USER"; return 0; }

  for e in "${B_ENTRY[@]}"; do
    if [[ $e == *.py ]] && [ -z "$venv" ]; then
      venv=$(find_venv "$B_DIR" "${B_LEGACY:-$e}") \
        || { warn "$B_TITLE: не нашёл venv. Запусти бота как обычно и повтори inst.sh."; return 0; }
    fi
  done

  local new_units=()
  for i in "${!B_UNITS[@]}"; do
    u=${B_UNITS[$i]} e=${B_ENTRY[$i]}
    [ -f "$UNIT_DIR/$u.service" ] || new_units+=("$u")
    execl=$(exec_line "$B_DIR" "$e" "$venv")
    extra=""
    [ "$i" -gt 0 ] && extra="Wants=${B_UNITS[0]}.service"$'\n'"After=${B_UNITS[0]}.service"
    put_file "$UNIT_DIR/$u.service" 644 <<EOF
# создано inst.sh из $BOTS_D/$id.conf
[Unit]
Description=$B_TITLE ($u)
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10
$extra

[Service]
Type=simple${B_USER:+
User=$B_USER}
WorkingDirectory=$B_DIR
ExecStart=$execl
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
$HARDEN

[Install]
WantedBy=multi-user.target
EOF
  done

  # старый ручной запуск (tmux и т.п.) останавливаем только при первом создании служб
  if [ ${#new_units[@]} -gt 0 ] && [ "$mode" = install ] && [ -n "$B_LEGACY" ] \
     && [ -n "$(pids_in "$B_DIR" "$B_LEGACY")" ]; then
    if [ -n "$B_PRESTOP" ]; then
      read -ra pre <<< "$B_PRESTOP"
      if [[ ${pre[0]} =~ ^[A-Za-z0-9._-]+\.sh$ && -f $B_DIR/${pre[0]} ]]; then
        (cd "$B_DIR" && timeout 60 bash "${pre[@]}") >/dev/null 2>&1 || true
        sleep 2
      fi
    fi
    for p in $(pids_in "$B_DIR" "$B_LEGACY"); do kill "$p" 2>/dev/null || true; done
    ok "$B_TITLE: ручной запуск остановлен — теперь это служба"
  fi
  BOT_UNITS+=("${B_UNITS[@]}")
  ok "$B_TITLE: ${B_UNITS[*]}${venv:+ (venv $venv)}"
}

step_bots() {
  step "Боты"
  BOT_UNITS=()
  local id n=0
  for id in $(bot_ids); do setup_bot_units "$id" "${1:-update}"; n=$((n + 1)); done
  [ "$n" -gt 0 ] || warn "в $BOTS_D нет ботов — добавь: bash inst.sh add"
}

# Есть ли папка в настройках веб-сервера. Права 700 закрыли бы ему доступ к файлам сайта
web_serves() { grep -rqsP -- "\Q$1\E(?![\w.-])" "${WEB_CONF[@]}"; }

step_secrets() {   # $1 — чью папку закрыть: id нового бота или all. При обновлении права папок не трогаем: их мог поменять ты
  local id f n=0
  for id in $(bot_ids); do
    bot_load "$id" || continue
    if [ -d "$B_DIR" ] && [[ ${1:-} == all || ${1:-} == "$id" ]]; then
      if web_serves "$B_DIR"; then
        chmod o-w "$B_DIR"
        warn "$B_DIR: отсюда раздаёт файлы веб-сервер, поэтому папку не закрываю. Проверь, что он не отдаёт код и базы"
      else
        chmod 700 "$B_DIR"; ok "$B_DIR: права 700, другим пользователям сервера папка закрыта"
      fi
    fi
    for f in $B_SECRETS; do
      [[ $f != *..* && $f != /* ]] || continue
      [ -e "$B_DIR/$f" ] && [ ! -L "$B_DIR/$f" ] && chmod 600 "$B_DIR/$f" && n=$((n + 1))
    done
  done
  ok "секреты ботов: $n файл(ов) с правами 600"
}

# Весь сервер предпочитает IPv4. Если у сервера есть IPv6, но маршрут по нему до части
# сервисов (Telegram и др.) не работает, программы сначала ждут таймаут по IPv6 и только
# потом идут по IPv4 — отсюда задержки у ботов. Правило glibc действует на все программы.
# Файл перечитывается автоматически, перезапуск не нужен. IPv6 при этом не отключается.
gai_has_rule() { grep -Eq '^[[:space:]]*precedence[[:space:]]+::ffff:0:0/96[[:space:]]+100' "$GAI_CONF" 2>/dev/null; }

step_prefer_ipv4() {
  if [ "$(get_conf PREFER_IPV4 1)" != 1 ]; then return 0; fi
  if gai_has_rule; then ok "сеть: IPv4 в приоритете"; return 0; fi
  {
    [ -f "$GAI_CONF" ] && cat "$GAI_CONF"
    printf '\n%s (убрать: bash inst.sh ipv4 off)\n%s\n' "$GAI_MARK" "$GAI_LINE"
  } | put_file_from_pipe "$GAI_CONF" 644
  ok "сеть: весь сервер теперь предпочитает IPv4 ($(getent ahosts api.telegram.org 2>/dev/null | awk 'NR==1{print "api.telegram.org → " $1}'))"
}

gai_remove_rule() {
  [ -f "$GAI_CONF" ] || return 0
  { grep -vxF -e "$GAI_LINE" "$GAI_CONF" | grep -vF -e "$GAI_MARK" || true; } | put_file_from_pipe "$GAI_CONF" 644
}

step_ssh() {
  local f=$SSH_CONF
  server_setup && [ -d /etc/ssh/sshd_config.d ] || return 0
  put_file "$f" 644 <<'EOF'
X11Forwarding no
MaxAuthTries 3
EOF
  is_changed "$f" || return 0
  if sshd -t 2>/dev/null; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
    ok "SSH: X11Forwarding no, MaxAuthTries 3 (текущая сессия не прервётся)"
  else
    rm -f "$f"; warn "SSH: настройки не прошли проверку sshd -t, оставил как было"
  fi
}

# Перезапускает только то, что изменилось. Возвращает 1, если srvbot не поднялся.
step_start() {
  local u restart_bots=() any_unit=0 f
  for f in "${CHANGED[@]}"; do [[ $f == "$UNIT_DIR"/* ]] && any_unit=1; done
  [ "$any_unit" = 1 ] && systemctl daemon-reload
  if [ "$NEW_TIMER" = 1 ] && server_setup; then systemctl enable -q --now vps-autoupdate.timer; fi

  for u in "${BOT_UNITS[@]}"; do
    systemctl is-enabled -q "$u" 2>/dev/null || systemctl enable -q "$u"
    if is_changed "$UNIT_DIR/$u.service" || ! systemctl is-active -q "$u"; then restart_bots+=("$u"); fi
  done
  for u in "${restart_bots[@]}"; do systemctl restart "$u" || true; done

  systemctl is-enabled -q srvbot 2>/dev/null || systemctl enable -q srvbot
  if [ ${#CHANGED[@]} -gt 0 ] || ! systemctl is-active -q srvbot; then systemctl restart srvbot; fi

  step "Проверка"
  local fail=0
  wait_active "${restart_bots[@]}" srvbot || true
  for u in "${restart_bots[@]}" srvbot; do
    if [[ " ${BAD[*]} " != *" $u "* ]]; then ok "$u работает"; continue; fi
    warn "$u НЕ работает:"; show_journal "$u"
    [ "$u" != srvbot ] || fail=1
  done
  return $fail
}

# ================================================================ режимы
mode_install() {
  [ -t 0 ] || die "установка спрашивает токен — запусти в обычном терминале"
  step "Установка srvbot"
  NEW_TIMER=1
  step_unpack
  init_registry
  step_config
  ask_system
  step_packages
  prepare_venv
  backup_current
  step_srvbot
  step_autoupdate
  step_bots install
  step_secrets all
  step_ssh
  step_prefer_ipv4
  step_start || die "srvbot не запустился — смотри лог выше"
  echo
  ok "Готово. Открой своего бота в Telegram — он уже прислал меню."
  echo "   Обновление: git pull (или новый bot.zip рядом) и снова bash inst.sh"
  echo "   Ещё бот: bash inst.sh add · ИИ: bash inst.sh ai · PIN: bash inst.sh pin · справка: bash inst.sh help"
  return 0
}

mode_update() {
  installed || die "srvbot ещё не установлен — запусти bash inst.sh"
  local force=${1:-} old_ver
  if [ -f "$PENDING" ]; then ( mode_recover ) || warn "прежняя версия не вернулась, ставлю новую поверх"; fi
  old_ver=$(payload_version "$(code_dir)")
  step "Обновление srvbot ${old_ver:-?}"
  step_unpack
  step_prefer_ipv4   # даже если версия srvbot та же
  if ! payload_differs && [ "$force" != --force ] && REQS_MIN=1 libs_ok; then
    ok "уже установлена эта версия (${NEW_VER:-?}). Проверить всё заново: bash inst.sh update --force"
    return 0
  fi
  step_packages
  init_registry
  step_config
  prepare_venv
  backup_current
  guard_on
  UPDATING=1; CHANGED+=(update)   # запущенный процесс мог остаться от другой версии — перезапускаем всегда
  step_srvbot
  step_autoupdate
  step_bots update
  step_secrets
  step_ssh
  if step_start && wait_ready; then
    UPDATING=0
    guard_off
    echo; ok "srvbot обновлён: ${old_ver:-?} → ${NEW_VER:-?}. Боты не перезапускались, если их службы не менялись."
    return 0
  fi
  return 1   # прежнюю версию вернёт on_exit
}

restore_from() {
  local b=$1 f
  has_code "$b" || die "в бэкапе $b нет кода бота"
  for f in srvctl vps-autoupdate.sh; do [ -f "$b/$f" ] || die "в бэкапе $b нет $f"; done
  CHANGED=()
  if [ -d "$b/venv" ]; then
    rm -rf "$APP/.venv.new"
    if cp -a "$b/venv" "$APP/.venv.new"; then use_new_venv
    else rm -rf "$APP/.venv.new"; warn "библиотеки из бэкапа не скопировались, оставил нынешние"; fi
  fi
  install_payload "$b"
  write_unit
  systemctl daemon-reload
  systemctl restart srvbot
  if wait_active srvbot; then guard_off; ok "откат выполнен: работает версия $(payload_version "$(code_dir)")"
  else warn "srvbot не работает и после отката:"; show_journal srvbot; exit 1; fi
}

mode_rollback() {
  installed || die "srvbot не установлен"
  local list b
  mapfile -t list < <(ls -1d "$BACKUPS"/*/ 2>/dev/null | sort -r)
  [ ${#list[@]} -gt 0 ] || die "бэкапов нет"
  # самый свежий бэкап может совпадать с текущей версией — берём первый отличающийся
  for b in "${list[@]}"; do same_code "${b%/}" "$(code_dir)" || break; done
  same_code "${b%/}" "$(code_dir)" && die "все бэкапы совпадают с текущей версией"
  ask_yes "Вернуть версию $(payload_version "${b%/}") из ${b%/}?" || exit 0
  restore_from "${b%/}"
}

mode_status() {
  local id u
  installed || die "srvbot не установлен"
  echo "srvbot: версия $(payload_version "$(code_dir)") · $(systemctl is-active srvbot)"
  echo "терминал/админ-действия: $(grep -sq '^ALLOW_ADMIN=1' "$POLICY" && echo разрешены || echo запрещены)"
  echo "доступ ИИ к серверу: $(sed -n 's/^MCP_MODE=//p' "$MCP_CONF" 2>/dev/null | grep . || echo off)"
  echo "автообновление: $(systemctl show -p NextElapseUSecRealtime --value vps-autoupdate.timer 2>/dev/null || echo ?)"
  echo "бэкапов srvbot: $(ls -1d "$BACKUPS"/*/ 2>/dev/null | wc -l)"
  echo; echo "Боты ($BOTS_D):"
  for id in $(bot_ids); do
    bot_load "$id" || { echo "  $id — ошибка в конфиге"; continue; }
    printf '  %-10s %s\n' "$id" "$B_DIR"
    for u in "${B_UNITS[@]}"; do printf '      %-16s %s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)"; done
  done
}

# Спрашивает, от кого запускать нового бота → BOT_USER (пусто — root). По умолчанию не root, если папка это позволяет
ask_bot_user() {   # $1 папка, $2 id
  local dir=$1 owner def
  owner=$(stat -c %U "$dir")
  if [[ $owner =~ ^[a-z_][a-z0-9_-]{0,31}$ && $owner != root ]]; then def=$owner
  elif [[ $dir == /root/* || $dir != /*/* ]]; then
    def=root
    warn "в $dir может работать только root: взломанный бот получит весь сервер. Безопаснее перенести его в /opt/$2 и подключить оттуда"
  else def=bot-$2; fi
  read -rp "От какого пользователя запускать бота (папка перейдёт ему; root — полный доступ к серверу) [$def]: " BOT_USER
  BOT_USER=${BOT_USER:-$def}
  if [ "$BOT_USER" = root ]; then BOT_USER=""; return 0; fi
  [[ $BOT_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ && $BOT_USER != srvbot && $BOT_USER != "$MCP_USER" ]] || die "недопустимое имя пользователя"
  [[ $dir == /*/* ]] || die "$dir — общая папка, отдельному пользователю её отдавать нельзя"
  id "$BOT_USER" >/dev/null 2>&1 \
    || useradd --system --user-group --no-create-home --home-dir "$dir" --shell /usr/sbin/nologin "$BOT_USER"
  runuser -u "$BOT_USER" -- test -x "$(dirname "$dir")" \
    || die "$BOT_USER не может попасть в $dir. Перенеси бота, например, в /opt/$2 или выбери root"
}

# venv мог остаться в чужой папке (например, python из /root) — бот от своего пользователя его не запустит
check_venv_user() {   # $1 папка бота, $2 venv
  local f
  for f in "$2/bin/python" "$(readlink -f "$2/bin/python")"; do
    [[ $f == "$1"/* ]] || runuser -u "$BOT_USER" -- test -x "$f" || die "$BOT_USER не может запустить $f: пересоздай venv в $1 или выбери root"
  done
}

mode_add() {
  installed || die "сначала установи srvbot: bash inst.sh"
  [ -t 0 ] || die "нужен интерактивный терминал"
  local dir id title entry unit units="" entries="" lib="" secrets="" f venv BOT_USER="" py=()
  step "Новый бот"
  read -rp "Папка бота (например /root/mybot): " dir
  dir=${dir%/}
  [[ $dir =~ ^/[A-Za-z0-9._/-]+$ && $dir != *..* && -d $dir ]] || die "нет такой папки (или в пути пробелы/спецсимволы)"
  id=$(basename "$dir" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_\n-' '-' | cut -c1-16)
  read -rp "Короткий id [$id]: " f; id=${f:-$id}
  [[ $id =~ ^[a-z0-9_-]{1,16}$ ]] || die "id: a-z 0-9 _ -, до 16 символов"
  [ -f "$BOTS_D/$id.conf" ] && die "бот $id уже есть ($BOTS_D/$id.conf)"
  read -rp "Название для кнопок [$id]: " title; title=${title:-$id}
  title=${title//\"/}

  echo "Чем запускается бот? Несколько служб — через пробел (первая стартует раньше остальных)."
  for f in main.py bot.py app.py run.py run_bot.sh start.sh; do [ -f "$dir/$f" ] && { entry=$f; break; }; done
  read -rp "Файл запуска [${entry:-}]: " f; entries=${f:-${entry:-}}
  [ -n "$entries" ] || die "не указан файл запуска"
  for e in $entries; do [ -f "$dir/$e" ] || die "нет файла $dir/$e"; done
  local n=0
  for e in $entries; do
    n=$((n + 1)); unit="$id-bot"; [ "$n" -gt 1 ] && unit="$id-$n"
    read -rp "Имя службы для $e [$unit]: " f; units="$units ${f:-$unit}"
  done

  ask_bot_user "$dir" "$id"
  if [[ " $entries" == *.py* ]]; then
    venv=$(find_venv "$dir" "${entries%% *}") || die "не нашёл venv в $dir — создай: python3 -m venv $dir/.venv"
    [ -z "$BOT_USER" ] || check_venv_user "$dir" "$venv"
    # папка уже принадлежит обычному пользователю — его код от root не запускаем
    [ "$(stat -c %U "$dir")" = root ] || py=(runuser -u "$(stat -c %U "$dir")" --)
    py+=("$venv/bin/python")
    "${py[@]}" -c 'import telebot' 2>/dev/null && lib="pyTelegramBotAPI:telebot"
    "${py[@]}" -c 'import aiogram' 2>/dev/null && lib="aiogram:aiogram"
  fi
  for f in .env config.json config.py; do [ -f "$dir/$f" ] && secrets="$secrets $f"; done
  while IFS= read -r f; do secrets="$secrets ${f#"$dir"/}"; done \
    < <(find "$dir" -maxdepth 2 \( -name '*.db' -o -name '*.sqlite*' -o -name '.env' \) -not -path '*/.venv/*' -type f 2>/dev/null)
  secrets=$(tr ' ' '\n' <<< "$secrets" | sort -u | grep -v '^$' | paste -sd ' ' -)

  put_file "$BOTS_D/$id.conf" 644 <<EOF
# добавлен bash inst.sh add $(date +%F). Поля — в $BOTS_D/README
TITLE="$title"
DIR="$dir"
UNITS="${units# }"
ENTRY="$entries"
CHECK="${entries%% *}"
SECRETS="$secrets"
LIB="$lib"
LEGACY="${entries%% *}"
USER="$BOT_USER"
EOF
  bot_load "$id" || { rm -f "$BOTS_D/$id.conf"; die "конфиг не прошёл проверку"; }
  ok "записан $BOTS_D/$id.conf"
  BOT_UNITS=()
  setup_bot_units "$id" install
  if [ -n "$BOT_USER" ]; then   # после остановки ручного запуска: он ещё мог создавать файлы от root
    sleep 1; chown -RhP "$BOT_USER:" "$dir"; ok "папка $dir принадлежит $BOT_USER"
  fi
  step_secrets "$id"
  CHANGED+=(registry)   # srvbot перечитает реестр при перезапуске
  step_start || exit 1
  ok "Бот $title подключён: автозапуск, кнопки в боте, деплой и автообновление библиотек."
}

mode_remove() {
  local id=${1:-} u
  [ -n "$id" ] || die "использование: bash inst.sh remove <id>  (список: bash inst.sh status)"
  bot_load "$id" || die "нет бота $id"
  ask_yes "Остановить и удалить службы ${B_UNITS[*]} и убрать $id из srvbot? Папка $B_DIR останется." || exit 0
  for u in "${B_UNITS[@]}"; do
    if grep -qs "^# создано inst.sh" "$UNIT_DIR/$u.service"; then
      systemctl disable --now "$u" 2>/dev/null || true
      rm -f "$UNIT_DIR/$u.service"
    else
      warn "$u создана не inst.sh — оставил"
    fi
  done
  rm -f "$BOTS_D/$id.conf"
  systemctl daemon-reload
  systemctl restart srvbot
  ok "$id отключён"
}

mode_ipv4() {
  installed || die "srvbot не установлен"
  case "${1:-}" in
    on)  set_conf PREFER_IPV4 1; step_prefer_ipv4 ;;
    off) set_conf PREFER_IPV4 0; gai_remove_rule
         ok "правило IPv4 убрано, порядок адресов — системный по умолчанию" ;;
    *)   gai_has_rule && echo "IPv4 в приоритете (выключить: bash inst.sh ipv4 off)" \
           || echo "порядок системный (включить: bash inst.sh ipv4 on)" ;;
  esac
}

mode_pin() {
  [ -f "$CONF" ] || die "srvbot ещё не установлен"
  set_pin
  systemctl restart srvbot && ok "srvbot перезапущен с новым PIN"
}

# Какие службы сервера показывать в боте как свои (кнопки без PIN и уведомления о падении)
ask_services() {
  local cur panel found u real list=()
  cur=$(get_conf MANAGED_UNITS "") panel=$(get_conf PANEL_PORT "")
  found=$(find "$UNIT_DIR" -maxdepth 1 -type f -name '*.service' ! -name 'srvbot.service' ! -name 'vps-autoupdate.service' \
          -printf '%f\n' 2>/dev/null | sed 's/\.service$//' | sort | paste -sd ' ' -)
  echo "Этими службами можно управлять из бота без PIN, и бот сообщит, если они упадут."
  echo "Подойдёт любая служба systemd, например nginx или docker. Свои боты подключаются отдельно: bash inst.sh add"
  [ -z "$found" ] || echo "Установлены на сервере: $found"
  read -rp "Службы через пробел (Enter — ${cur:-никакие}, «-» — никакие): " REPLY
  case $REPLY in "") REPLY=$cur ;; -) REPLY="" ;; esac
  for u in $REPLY; do
    u=${u%.service}
    [[ $u =~ ^[A-Za-z0-9_.@-]{1,64}$ && $u != srvbot ]] || { warn "$u: недопустимое имя, пропускаю"; continue; }
    systemctl cat "$u.service" >/dev/null 2>&1 || warn "$u: такой службы пока нет, но я её запомню"
    real=$(systemctl show -p Id --value "$u.service" 2>/dev/null || true); real=${real%.service}
    if [[ $real =~ ^[A-Za-z0-9_.@-]{1,64}$ && $real != "$u" && $real != srvbot ]]; then ok "$u — это $real"; u=$real; fi
    [[ " ${list[*]:-} " == *" $u "* ]] || list+=("$u")
  done
  set_conf MANAGED_UNITS "${list[*]:-}"
  read -rp "Порт веб-панели, если она есть (Enter — ${panel:-нет}, «-» — нет): " REPLY
  case $REPLY in "") REPLY=$panel ;; -) REPLY="" ;; esac
  if [ -n "$REPLY" ] && ! { [[ $REPLY =~ ^[1-9][0-9]{0,4}$ ]] && [ "$REPLY" -le 65535 ]; }; then
    warn "порт — число 1–65535, пропускаю"; REPLY=""
  fi
  set_conf PANEL_PORT "$REPLY"
  ok "службы: ${list[*]:-не выбраны} · порт панели: ${REPLY:-нет}"
}

mode_services() {
  installed || die "srvbot не установлен"
  [ -t 0 ] || die "нужен интерактивный терминал"
  ask_services
  systemctl restart srvbot && wait_active srvbot && ok "srvbot перезапущен"
}

# Адрес API, ключ и модель для раздела «ИИ». Ключ хранится только в config.env (600).
mode_ai() {
  installed || die "srvbot не установлен"
  local url key model
  if [ "${1:-}" = off ]; then
    set_conf AI_API_KEY ""
    systemctl restart srvbot && ok "ИИ выключен, ключ удалён из $CONF"
    return 0
  fi
  [ -t 0 ] || die "нужен интерактивный терминал"
  url=$(get_conf AI_BASE_URL "") model=$(get_conf AI_MODEL "$AI_MODEL_DEFAULT")
  read -rp "Адрес API [${url:-например https://api.example.com/v1}]: " key; url=${key:-$url}
  [[ $url =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._/-]*)?$ ]] || die "нужен адрес вида https://host/v1"
  read -rsp "Ключ API (ввод скрыт, Enter — оставить прежний): " key; echo
  key=${key:-$(get_conf AI_API_KEY "")}
  [[ $key =~ ^[A-Za-z0-9._~+/=:-]{8,512}$ ]] || die "ключ пустой или в нём недопустимые символы"
  read -rp "Модель [$model]: " REPLY; model=${REPLY:-$model}
  [[ $model =~ ^[A-Za-z0-9._:/@-]{1,128}$ ]] || die "недопустимое имя модели"
  set_conf AI_BASE_URL "$url"; set_conf AI_API_KEY "$key"; set_conf AI_MODEL "$model"
  unset key
  install_ai_lib
  systemctl restart srvbot && wait_active srvbot && ok "ИИ подключён: $model. Проверь в боте: /ai привет"
}

# Пользователь, запускалка и право бота запускать её (и только её) от имени этого пользователя
setup_mcp_user() {
  id "$MCP_USER" >/dev/null 2>&1 \
    || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$MCP_USER"
  put_file "$MCP_BIN" 755 <<EOF
#!/bin/sh
exec $APP/.venv/bin/python -I $APP/src/srvbot/mcp.py
EOF
  local tmp
  tmp=$(mktemp)
  echo "srvbot ALL=($MCP_USER) NOPASSWD: $MCP_BIN \"\"" > "$tmp"
  visudo -cqf "$tmp" || die "ошибка в правиле sudo"
  put_file "$MCP_SUDO" 440 < "$tmp"
  rm -f "$tmp"
}

remove_mcp_user() {
  rm -f "$MCP_SUDO" "$MCP_BIN" "$MCP_CONF"
  userdel "$MCP_USER" 2>/dev/null || true
}

# Печатает настоящий путь папки, если её можно открыть ИИ
mcp_dir() {
  local d
  [[ $1 =~ ^/[A-Za-z0-9._/-]+$ && $1 != *..* ]] || { warn "$1: нужен полный путь без пробелов" >&2; return 1; }
  d=$(realpath -e -- "$1" 2>/dev/null) && [ -d "$d" ] || { warn "$1: такой папки нет" >&2; return 1; }
  case $d/ in
    //|/proc/*|/sys/*|/dev/*|/run/*|/etc/srvbot/*|/etc/ssh/*|/root/.ssh/*) warn "$d: эту папку открывать нельзя" >&2; return 1 ;;
  esac
  echo "$d"
}

# Режим «полный» не даёт прав на чужие файлы. Сами права не меняем, только говорим, чего не хватает
check_mcp_access() {   # $1 — режим, $2 — папка
  local d=$2 bad acl=rX
  [ "$1" != full ] || acl=rwX
  if ! runuser -u "$MCP_USER" -- test -r "$d" -a -x "$d"; then
    warn "$d: у $MCP_USER нет прав на чтение$([ "$1" != full ] || echo " и запись"). Открыть (и :x на папки выше):"
  elif [ "$1" != full ]; then return 0
  elif ! runuser -u "$MCP_USER" -- test -w "$d"; then   # в саму папку пишется копия прежней версии файла
    warn "$d: у $MCP_USER нет прав на запись, менять файлы ИИ не сможет. Открыть:"
  else
    bad=$(runuser -u "$MCP_USER" -- timeout 20 find "$d" -xdev -name '.?*' -prune -o \( -type f -o -type d \) ! -writable -print -quit 2>/dev/null || true)
    [ -n "$bad" ] || return 0
    warn "$d: часть файлов ИИ изменить не сможет, например $bad. Открыть:"
  fi
  echo "     setfacl -R -m u:$MCP_USER:$acl $d"
  [ "$1" != full ] || echo "     setfacl -R -d -m u:$MCP_USER:$acl $d   # и для будущих файлов"
  echo "   Это откроет и файлы с паролями. Закрыть каждый такой обратно: setfacl -x u:$MCP_USER файл"
}

mode_mcp() {
  installed || die "srvbot не установлен"
  if [ "${1:-}" = off ]; then
    remove_mcp_user
    ok "доступ ИИ к серверу закрыт, пользователь $MCP_USER удалён"
    return 0
  fi
  [ -t 0 ] || die "нужен интерактивный терминал"
  [ -f "$APP/src/srvbot/mcp.py" ] || die "нужна версия 4.1 или новее: bash inst.sh update"
  local mode=read logs=0 cur d real dirs=() a
  cur=$(sed -n 's/^MCP_DIRS=//p' "$MCP_CONF" 2>/dev/null || true)
  echo "ИИ будет работать от отдельного пользователя $MCP_USER: без root и sudo, токен и ключ API ему не видны."
  warn "Всё, что ИИ прочитает, уходит на адрес API: $(get_conf AI_BASE_URL "ещё не задан, спросит bash inst.sh ai")"
  read -rp "Папки, которые ему открыть, через пробел (Enter — ${cur:-никакие}, «-» — никакие): " a
  case $a in "") a=$cur ;; -) a="" ;; esac
  for d in $a; do real=$(mcp_dir "$d") && dirs+=("$real"); done
  read -rp "Разрешить читать журналы служб? [y/N] " a
  if [[ $a =~ ^[YyДд]$ ]]; then logs=1; fi
  echo "Режим: 1 — только чтение; 2 — полный: ещё запись файлов и команды без root, каждое действие ты подтверждаешь."
  read -rp "Режим [1]: " a
  case $a in ""|1) ;; 2) mode=full ;; *) die "нужно 1 или 2" ;; esac
  if [ "$mode" = full ]; then
    warn "В папке с кодом бота или сайта ИИ сможет изменить то, что потом выполнится с правами этого бота. Читай каждую правку до «Да»."
  fi

  setup_mcp_user
  if [ "$logs" = 1 ]; then usermod -aG systemd-journal "$MCP_USER"
  else gpasswd -d "$MCP_USER" systemd-journal >/dev/null 2>&1 || true; fi
  put_file "$MCP_CONF" 644 <<EOF
# Доступ ИИ к серверу. Менять: bash inst.sh mcp
MCP_MODE=$mode
MCP_DIRS=${dirs[*]:-}
MCP_LOGS=$logs
EOF
  for d in "${dirs[@]}"; do check_mcp_access "$mode" "$d"; done
  # проверяем тем же путём, каким ходит бот
  a=$(echo '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | runuser -u srvbot -- sudo -n "$SRVCTL" mcp 2>/dev/null || true)
  [[ $a == *'"host_status"'* ]] || die "сервер MCP не ответил: проверь sudo и $MCP_CONF"
  ok "доступ ИИ: $([ "$mode" = full ] && echo "полный, без root" || echo "только чтение") · папки: ${dirs[*]:-никакие} · журналы: $([ "$logs" = 1 ] && echo да || echo нет)"
  [ -n "$(get_conf AI_API_KEY "")" ] || echo "   Сам ИИ ещё не подключён: bash inst.sh ai"
}

mode_reconfigure() {
  installed || die "srvbot не установлен"
  step_config new
  systemctl restart srvbot && wait_active srvbot && ok "srvbot перезапущен с новыми настройками"
}

mode_uninstall() {
  ask_yes "Удалить srvbot? Боты и их службы останутся." || exit 0
  systemctl disable --now srvbot.service vps-autoupdate.timer 2>/dev/null || true
  guard_off
  rm -f "$UNIT_DIR/srvbot.service" "$UNIT_DIR"/vps-autoupdate.{service,timer}
  rm -rf "$UNIT_DIR/vps-autoupdate.timer.d"
  rm -f /etc/sudoers.d/srvbot "$SRVCTL" "$AUTOUPD"
  remove_mcp_user
  rm -rf "$APP" /var/lib/srvbot /var/lib/srvbot-selfupdate
  gai_remove_rule
  userdel srvbot 2>/dev/null || true
  systemctl daemon-reload
  ok "srvbot удалён. Оставлены: службы ботов, $CONF_DIR (настройки и реестр), $BACKUPS."
  echo "   Удалить и их: rm -r $CONF_DIR $BACKUPS"
  server_setup || return 0
  echo "   Настройки сервера тоже остались, они полезны и без бота:"
  echo "   • ежедневные патчи безопасности. Выключить: dpkg-reconfigure unattended-upgrades"
  [ ! -f "$SSH_CONF" ] || echo "   • SSH: MaxAuthTries 3, без X11. Убрать: rm $SSH_CONF && systemctl reload ssh"
}

usage() { sed -n '3,28p' "${BASH_SOURCE[0]}" | sed 's/^#  \{0,1\}//'; }

main() {
  [ "$(id -u)" = 0 ] || die "запусти от root: sudo bash inst.sh"
  command -v systemctl >/dev/null || die "нужен systemd"
  command -v python3 >/dev/null || die "нужен python3"
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "нужен Python 3.10 или новее (Ubuntu 22.04+)"
  exec 9>/run/srvbot-inst.lock
  if [ "${1:-}" = recover ]; then flock -w 120 9 || true; fi   # оборванная установка могла ещё не освободить замок
  flock -n 9 || die "inst.sh уже выполняется в другом окне"

  case "${1:-auto}" in
    auto)        if installed; then mode_update; else mode_install; fi ;;
    install)     installed && die "уже установлен: bash inst.sh update (или reconfigure)"; mode_install ;;
    update)      mode_update "${2:-}" ;;
    rollback)    mode_rollback ;;
    recover)     mode_recover ;;   # зовёт служба srvbot-recover
    status)      mode_status ;;
    add)         mode_add ;;
    remove)      mode_remove "${2:-}" ;;
    reconfigure) mode_reconfigure ;;
    pin)         mode_pin ;;
    services)    mode_services ;;
    ai)          mode_ai "${2:-}" ;;
    mcp)         mode_mcp "${2:-}" ;;
    ipv4)        mode_ipv4 "${2:-}" ;;
    uninstall)   mode_uninstall ;;
    help|-h|--help) usage ;;
    *)           usage; exit 2 ;;
  esac
}

main "$@"
