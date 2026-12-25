#!/usr/bin/env bash
# vps-autoupdate.sh — патчи безопасности Ubuntu + обновление Python-зависимостей ботов.
# Запускается службой vps-autoupdate.service по таймеру (вс 04:30) или кнопкой в srvbot.
# Полный лог: /var/log/vps-autoupdate.log (600). Краткий итог для srvbot:
# /var/lib/vps-autoupdate/last-run.txt (644, только имена пакетов и статусы).
set -uo pipefail

LOG=/var/log/vps-autoupdate.log
SUMMARY=/var/lib/vps-autoupdate/last-run.txt
BOTS_D=/etc/srvbot/bots.d   # реестр ботов (ведёт inst.sh)
# Список: "имя|папка|не обновлять|модуль для тестового import|службы для перезапуска|пользователь (пусто — root)".
# srvbot — всегда; остальные боты — из реестра (поля DIR, LIB="пакет:модуль", RESTART/UNITS).
BOTS=("srvbot|/opt/srvbot|pyTelegramBotAPI anthropic|telebot|srvbot|")
load_registry() {
  local f id line rx='^(DIR|UNITS|LIB|RESTART|USER)="([^"]*)"'
  for f in "$BOTS_D"/*.conf; do
    [ -f "$f" ] || continue
    id=$(basename "$f" .conf)
    [[ $id =~ ^[a-z0-9_-]{1,16}$ ]] || continue
    local DIR="" UNITS="" LIB="" RESTART="" USER=""
    while IFS= read -r line || [ -n "$line" ]; do
      [[ $line =~ $rx ]] && printf -v "${BASH_REMATCH[1]}" '%s' "${BASH_REMATCH[2]}"
    done < "$f"
    [[ $DIR =~ ^/[A-Za-z0-9._/-]+$ && $DIR != *..* ]] || continue
    [[ ${LIB%%:*} =~ ^[A-Za-z0-9_.-]*$ && ${LIB#*:} =~ ^[A-Za-z0-9_.]*$ ]] || LIB=""
    [[ "${RESTART:-$UNITS}" =~ ^[A-Za-z0-9_.\ -]*$ ]] || continue
    [[ -z $USER || $USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || continue
    [ "$USER" = root ] && USER=""
    BOTS+=("$id|$DIR|${LIB%%:*}|${LIB#*:}|${RESTART:-$UNITS}|$USER")
  done
  return 0
}
load_registry

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

mkdir -p "$(dirname "$SUMMARY")"
SUM_TMP=$(mktemp)
trap 'rm -f "$SUM_TMP"' EXIT
log() { local l; l="$(date '+%F %T') $*"; echo "$l" >> "$LOG"; echo "$l" >> "$SUM_TMP"; [ -t 1 ] && echo "$*"; return 0; }

exec 9>/run/vps-autoupdate.lock
flock -n 9 || { echo "уже запущен"; exit 0; }

touch "$LOG"
[ "$(stat -c %s "$LOG")" -gt 5000000 ] && tail -n 3000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
chmod 600 "$LOG"   # после обрезки: новый файл создаётся с обычными правами

log "==================== старт ===================="

# ---------------------------------------------------------------- Ubuntu
if apt-get update -qq >> "$LOG" 2>&1; then
  if command -v unattended-upgrade >/dev/null; then
    if unattended-upgrade -v >> "$LOG" 2>&1; then log "Ubuntu: патчи безопасности применены"
    else log "Ubuntu: ОШИБКА unattended-upgrade"; fi
  else
    log "Ubuntu: ОШИБКА — не установлен unattended-upgrades"
  fi
else
  log "Ubuntu: ОШИБКА apt-get update"
fi
[ -f /var/run/reboot-required ] && log "ВНИМАНИЕ: нужна перезагрузка ($(tr '\n' ' ' < /var/run/reboot-required.pkgs 2>/dev/null))"

# ---------------------------------------------------------------- Python
find_venv() {
  local v
  for v in "$1/.venv" "$1/venv" "$1/env"; do [ -x "$v/bin/python" ] && { echo "$v"; return; }; done
}

osv_check() {  # $1 имя, дальше — команда запуска python
  local out l name=$1
  shift
  out=$("$@" - "$name" 2>/dev/null <<'PY'
import json, sys, urllib.request, importlib.metadata as m
name = sys.argv[1]
pk = sorted({(d.metadata["Name"], d.version) for d in m.distributions()})
q = {"queries": [{"package": {"name": n, "ecosystem": "PyPI"}, "version": v} for n, v in pk]}
req = urllib.request.Request("https://api.osv.dev/v1/querybatch", json.dumps(q).encode(),
                             {"Content-Type": "application/json"})
res = json.load(urllib.request.urlopen(req, timeout=30))["results"]
bad = [(n, v, [x["id"] for x in r.get("vulns", []) if x["id"].startswith("GHSA")]) for (n, v), r in zip(pk, res)]
bad = [b for b in bad if b[2]]
for n, v, ids in bad:
    print(f"{name}: УЯЗВИМОСТЬ ОСТАЛАСЬ {n}=={v} ({len(ids)} шт.)")
if not bad:
    print(f"{name}: известных уязвимостей в библиотеках нет")
PY
) || { log "$name: проверка уязвимостей не удалась (нет сети?)"; return; }
  while IFS= read -r l; do [ -n "$l" ] && log "$l"; done <<< "$out"
}

update_bot() {
  local name dir hold imp units user u venv py snap cons outdated pkgs p h skip changed=0
  IFS='|' read -r name dir hold imp units user <<< "$1"
  [ -d "$dir" ] || return
  venv=$(find_venv "$dir")
  [ -z "$venv" ] && { log "$name: venv не найден, пропускаю"; return; }
  py=("$venv/bin/python")
  # venv принадлежит боту: от root его код запускать нельзя
  [ -n "$user" ] && py=(runuser -u "$user" -- env HOME="$dir" "$venv/bin/python")

  snap="$(dirname "$SUMMARY")/$name.pip-snapshot.txt"   # не в папке бота: там на это имя могли подложить ссылку
  "${py[@]}" -m pip freeze > "$snap" 2>> "$LOG" || { log "$name: ОШИБКА pip freeze, пропускаю"; return; }
  chmod 644 "$snap"
  "${py[@]}" -m pip install -q --disable-pip-version-check -U pip >> "$LOG" 2>&1

  outdated=$("${py[@]}" -m pip list --outdated --format=json --disable-pip-version-check 2>/dev/null |
             "${py[@]}" -c 'import json,sys; print(" ".join(p["name"] for p in json.load(sys.stdin)))' 2>/dev/null)
  pkgs=""
  for p in $outdated; do
    skip=0
    for h in $hold pip; do [ "${p,,}" = "${h,,}" ] && skip=1; done
    [ "$skip" = 0 ] && pkgs="$pkgs $p"
  done

  if [ -z "$pkgs" ]; then
    log "$name: библиотеки актуальны"
  else
    cons=$(mktemp); chmod 644 "$cons"
    for h in $hold; do grep -i "^$h==" "$snap" >> "$cons"; done
    # shellcheck disable=SC2086
    if "${py[@]}" -m pip install -q --disable-pip-version-check -U -c "$cons" $pkgs >> "$LOG" 2>&1 \
       && "${py[@]}" -m pip check >> "$LOG" 2>&1 \
       && { [ -z "$imp" ] || (cd "$dir" && "${py[@]}" -c "import $imp") >> "$LOG" 2>&1; }; then
      log "$name: обновлено:$pkgs"
      changed=1
    else
      log "$name: ОШИБКА после обновления, откатываю"
      if "${py[@]}" -m pip install -q --disable-pip-version-check -r "$snap" >> "$LOG" 2>&1; then log "$name: откат выполнен"
      else log "$name: ОТКАТ НЕ УДАЛСЯ, вручную: ${py[*]} -m pip install -r $snap"; fi
    fi
    rm -f "$cons"
  fi

  osv_check "$name" "${py[@]}"

  [ "$changed" = 1 ] || return 0
  for u in $units; do
    systemctl is-active -q "$u" || continue
    systemctl restart "$u"
    sleep 8
    if systemctl is-active -q "$u"; then log "$name: $u перезапущена с новыми библиотеками"
    else log "$name: ОШИБКА — после перезапуска служба $u не работает"; fi
  done
}

for b in "${BOTS[@]}"; do update_bot "$b"; done

log "==================== готово ===================="
install -m 644 "$SUM_TMP" "$SUMMARY"
