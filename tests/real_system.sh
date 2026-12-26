#!/usr/bin/env bash
# srvctl на настоящих ufw, systemd и runuser. Меняет фаервол и ставит службы, поэтому работает только в CI.
set -uo pipefail
[ "${CI:-}" = true ] && [ "$(id -u)" = 0 ] || { echo "только для CI, от root"; exit 2; }
cd "$(dirname "$0")/.." || exit 1

fails=0
want() {   # want <код> <текст> <команда…> — код возврата и кусок ответа
  local code=$1 text=$2 out rc; shift 2
  out=$("$@" 2>&1); rc=$?
  if [ "$rc" = "$code" ] && [[ $out == *"$text"* ]]; then echo "ok   $*"
  else echo "FAIL $* → код $rc, ждали $code и «$text»:"; sed 's/^/     /' <<< "$out"
    note "$* → код $rc, ждали $code и «$text»: ${out:0:600}"; fails=$((fails + 1)); fi
}
note() { [ -z "${CI:-}" ] || echo "::error title=real_system::$(tr '\n' '|' <<< "$1")"; }   # видно на странице запуска без входа в GitHub
rule() { ufw status numbered | sed -nE "s/^\[ *$1\] +//p" | tr -s ' ' | sed 's/ $//'; }
is() { if [ "$1" = "$2" ]; then echo "ok   $1"; else echo "FAIL «$1», ждали «$2»"; note "«$1», ждали «$2»"; fails=$((fails + 1)); fi; }

command -v ufw >/dev/null || { apt-get update -qq && apt-get install -y -qq ufw >/dev/null; }
# Без IPv6 у правила нет второй половины, и удаляется оно целиком
half_left() { if ip6tables -L -n >/dev/null 2>&1 && [ -e /proc/net/if_inet6 ]; then want 4 "осталось для IPv6" "$@"; else want 0 "правило удалено" "$@"; fi; }

install -m 755 scripts/srvctl /usr/local/sbin/srvctl
mkdir -p /etc/srvbot/bots.d; echo ALLOW_ADMIN=1 > /etc/srvbot/policy

echo "== фаервол"
ufw allow 22/tcp >/dev/null; ufw --force enable >/dev/null
# «чужой компьютер» — отдельное сетевое пространство с адресом 10.77.0.2
ip netns add guest; ip link add h0 type veth peer name g0 netns guest
ip addr add 10.77.0.1/24 dev h0; ip link set h0 up
ip -n guest addr add 10.77.0.2/24 dev g0; ip -n guest link set g0 up
mkdir -p /tmp/www; python3 -m http.server 8080 --directory /tmp/www >/dev/null 2>&1 & web=$!
trap 'kill $web' EXIT
sleep 2
visit() { ip netns exec guest curl -s -o /dev/null -m 3 http://10.77.0.1:8080/ && echo открыт || echo закрыт; }

is "$(visit)" закрыт
want 0 "порт 8080 открыт для всех" srvctl ufwadd allow tcp 8080 any;   is "$(visit)" открыт
want 0 "порт 8080 закрыт для всех" srvctl ufwadd deny any 8080 any;    is "$(visit)" закрыт
want 4 "раньше срабатывает запрет" srvctl ufwadd allow tcp 8080 any;   is "$(visit)" закрыт
want 0 "только для 10.77.0.2" srvctl ufwrestrict 8080 10.77.0.2/32;    is "$(visit)" открыт
is "$(rule 1)" "8080 ALLOW IN 10.77.0.2"
is "$(rule 2)" "8080 DENY IN Anywhere"
want 0 "только для 10.77.0.9" srvctl ufwrestrict 8080 10.77.0.9/32;    is "$(visit)" закрыт
want 0 "открыт для 10.77.0.2" srvctl ufwadd allow tcp 8080 10.77.0.2/32; is "$(visit)" открыт
want 0 "заблокирован" srvctl ufwban 10.77.0.2/32;                      is "$(visit)" закрыт
want 2 "потеряешь доступ" srvctl ufwadd deny tcp 20:30 any
want 0 "открыт" srvctl ufwadd allow tcp 7070 any
n=$(ufw status numbered | grep 7070 | grep -v v6 | sed -E 's/^\[ *([0-9]+)\].*/\1/')
half_left srvctl ufwdel "$n"
ufw --force reset >/dev/null; ufw allow from 10.9.9.9 to any port 22 >/dev/null; ufw allow 20:30/tcp >/dev/null; ufw --force enable >/dev/null
want 2 "не удаляю" srvctl ufwdel 2
want 0 "открыт" srvctl ufwadd allow tcp 22 any
half_left srvctl ufwdel 2
want 2 "слишком большая" srvctl ufwban 0.0.0.0/1
ufw --force disable >/dev/null
want 4 "ВЫКЛЮЧЕН" srvctl ufwadd allow tcp 7071 any

echo "== службы"
unit() { printf '[Service]\nExecStart=%s\n%s\n' "$2" "${3:-}" > "/etc/systemd/system/$1.service"; systemctl daemon-reload; }
unit t-good "/bin/sleep 600"; unit t-bad "/bin/sh -c 'sleep 1; exit 1'"; unit t-loop "/bin/sh -c 'exit 1'" "Restart=always
RestartSec=5"
want 0 "состояние: active" srvctl svcany start t-good
unit t-fixed "/bin/false" "Restart=on-failure
RestartSec=0"
systemctl start t-fixed; sleep 3; is "$(systemctl is-active t-fixed)" failed
unit t-fixed "/bin/sleep 600" "Restart=on-failure
RestartSec=0"
want 0 "состояние: active" srvctl svcany start t-fixed
want 1 "состояние: failed" srvctl svcany start t-bad
want 1 "состояние: activating" srvctl svcany start t-loop
want 0 "состояние: inactive" srvctl svcany stop t-good
systemctl stop t-loop

echo "== второе имя службы"
unit t-real "/bin/sleep 600" "[Install]
Alias=t-alias.service"
systemctl enable -q t-real; systemctl start t-real
is "$(systemctl show -p Id --value t-alias.service)" t-real.service
want 0 "t-alias.service" systemctl show -p Names t-alias
systemctl disable -q --now t-real

echo "== обновление самого бота (вместо GitHub — папка, вместо установщика — запись в файл)"
mkdir -p /srv/rel/v9.9 /opt/srvbot/src/srvbot; echo 'VERSION = "4.5"' > /opt/srvbot/src/srvbot/__init__.py
echo 'echo "режим $1"; id -un; sleep 3; echo готово > /srv/rel/done' > /srv/rel/v9.9/inst.sh
python3 -c 'import zipfile; zipfile.ZipFile("/srv/rel/v9.9/bot.zip", "w").writestr("src/srvbot/__init__.py", "VERSION = \"9.9\"\n")'
(cd /srv/rel/v9.9 && sha256sum bot.zip inst.sh > SHA256SUMS)
sed -i 's#^RELEASES=.*#RELEASES=file:///srv/rel#' /usr/local/sbin/srvctl
want 0 "запущено" srvctl selfupdate 9.9
is "$(systemctl is-active srvbot-selfupdate)" active
want 1 "уже идёт" srvctl selfupdate 9.9
sleep 5; is "$(cat /srv/rel/done)" готово; is "$(systemctl is-active srvbot-selfupdate)" inactive
want 0 "режим update" srvctl selfupdlog
echo x >> /srv/rel/v9.9/inst.sh
want 1 "не совпала" srvctl selfupdate 9.9
rm -r /opt/srvbot

echo "== терминал"
want 5 "__SRVBOT__ 5 /srv" bash -c 'printf "cd /srv; exit 5" | srvctl exec /root'
want 0 "__SRVBOT__ 0 /root" bash -c 'printf "seq 200000" | srvctl exec /root'

echo "== ИИ пишет в домашнюю папку, хотя бот видит её только для чтения"
useradd --system --no-create-home srvbot; useradd --system --no-create-home srvbot-mcp
mkdir -p /home/site; chown srvbot-mcp /home/site
install -m 644 src/srvbot/mcp.py /usr/local/lib/srvbot_mcp.py
printf '#!/bin/sh\nexec /usr/bin/python3 -I /usr/local/lib/srvbot_mcp.py\n' > /usr/local/bin/srvbot-mcp; chmod 755 /usr/local/bin/srvbot-mcp
printf 'MCP_MODE=full\nMCP_DIRS=/home/site\nMCP_LOGS=0\n' > /etc/srvbot/mcp.env
echo 'srvbot ALL=(root) NOPASSWD: /usr/local/sbin/srvctl' > /etc/sudoers.d/srvbot
ask='{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"NAME","arguments":ARGS}}'
sandbox() { systemd-run --quiet --wait --pipe --collect --uid=srvbot -p ProtectHome=read-only -p ProtectSystem=full -p PrivateTmp=yes "$@"; }
mcp_ask() { sed -e "s#NAME#$1#" -e "s#ARGS#$2#" <<< "$ask" | sandbox sudo -n /usr/local/sbin/srvctl mcp; }
want 0 '"isError": false' mcp_ask write_file '{"path":"/home/site/a.txt","content":"ok"}'
is "$(cat /home/site/a.txt)" ok; is "$(stat -c %U /home/site/a.txt)" srvbot-mcp
want 0 "uid=" mcp_ask run_command '{"command":"id"}'
want 0 "(srvbot-mcp)" mcp_ask run_command '{"command":"id"}'
{ echo 'MCP_USER=srvbot-mcp; warn() { echo "! $*"; }'; sed -n '/^check_mcp_access() {/,/^}/p' inst.sh; echo 'check_mcp_access "$@"'; } > /tmp/access.sh
mkdir -p /srv/www/sub; echo 1 > /srv/www/sub/a.txt
is "$(bash /tmp/access.sh read /srv/www)" ""
want 0 "нет прав на запись" bash /tmp/access.sh full /srv/www
chown srvbot-mcp /srv/www
want 0 "например /srv/www/sub" bash /tmp/access.sh full /srv/www
chown -R srvbot-mcp /srv/www; echo 1 > /srv/www/.env
is "$(bash /tmp/access.sh full /srv/www)" ""
echo видно > /tmp/real-tmp.txt
want 0 "real-tmp.txt" sandbox sudo -n /usr/local/sbin/srvctl ls /tmp
want 0 "видно" sandbox sudo -n /usr/local/sbin/srvctl head /tmp/real-tmp.txt

echo "== файлы"
mkdir -p /mnt/small; mount -t tmpfs -o size=1m tmpfs /mnt/small; echo старое > /mnt/small/f
want 1 "не полностью" bash -c 'head -c 3000000 /dev/zero | srvctl put /mnt/small/f 3000000'
is "$(cat /mnt/small/f)" старое
want 0 "сохранено" bash -c 'printf новое | srvctl put /mnt/small/f 10'
is "$(cat /mnt/small/f)" новое

echo "== деплой от имени обычного пользователя"
useradd --system --no-create-home demo; mkdir -p /srv/demo
zip_of() { python3 -c 'import sys, zipfile
with zipfile.ZipFile("/tmp/new.zip", "w") as z:
    for a in sys.argv[1:]:
        z.writestr(*a.split("=", 1))' "$@"; }
work='import time; time.sleep(9999)'
echo "$work" > /srv/demo/main.py; echo 1 > /srv/demo/app.db; chown -R demo /srv/demo
unit demo-bot "/usr/bin/python3 /srv/demo/main.py" "User=demo
Restart=always
RestartSec=1"
printf 'DIR="/srv/demo"\nUNITS="demo-bot"\nUSER="demo"\n' > /etc/srvbot/bots.d/demo.conf
systemctl start demo-bot
zip_of "main.py=import time; time.sleep(3); raise SystemExit(1)" "extra/new.py=1" "app.db=0"
want 0 "RESULT rolledback" bash -c 'srvctl deploy demo < /tmp/new.zip'
is "$(cat /srv/demo/main.py)" "$work"; is "$(cat /srv/demo/app.db)" 1; is "$(ls /srv/demo | tr '\n' ' ')" "app.db main.py "
zip_of "main.py=$work # v2" "extra/new.py=1"
want 0 "RESULT ok" bash -c 'srvctl deploy demo < /tmp/new.zip'
is "$(cat /srv/demo/main.py)" "$work # v2"; is "$(stat -c %U /srv/demo/main.py)" demo
want 0 "RESULT ok" srvctl rollback demo "$(srvctl backups demo | tail -n 1 | cut -f1)"
is "$(cat /srv/demo/main.py)" "$work"; is "$(ls /srv/demo | tr '\n' ' ')" "app.db main.py "
echo "-- возврат на новую версию и снова откат"
newest() { srvctl backups demo | head -n 1 | cut -f1; }
want 0 "RESULT ok" srvctl rollback demo "$(newest)"
is "$(cat /srv/demo/main.py)" "$work # v2"; is "$(ls /srv/demo | tr '\n' ' ')" "app.db extra main.py "
want 0 "RESULT ok" srvctl rollback demo "$(newest)"
is "$(cat /srv/demo/main.py)" "$work"; is "$(cat /srv/demo/app.db)" 1; is "$(ls /srv/demo | tr '\n' ' ')" "app.db main.py "

echo "== обновление настоящим установщиком: сорванное возвращает и код, и библиотеки"
rm -f /etc/srvbot/bots.d/*.conf; mkdir -p /etc/srvbot /opt/srvbot/src /srv/next
printf 'BOT_TOKEN=x\nADMIN_IDS=1\nTERMINAL_PIN_HASH=x\nMANAGED_UNITS=\nPREFER_IPV4=0\n' > /etc/srvbot/config.env
echo ALLOW_ADMIN=0 > /etc/srvbot/policy
cp -R inst.sh src scripts /srv/next/
next() {   # next <версия> <psutil> <что делает бот> — вместо бота маленькая программа
  echo "VERSION = \"$1\"" > /srv/next/src/srvbot/__init__.py
  sed "s/psutil==[0-9.]*/psutil==$2/" inst.sh > /srv/next/inst.sh
  printf 'import os, sys, time, psutil, telebot\nready = lambda: open("/var/lib/srvbot/ready", "w").write(os.environ["INVOCATION_ID"])\n%s\n' "$3" \
    > /srv/next/src/srvbot/__main__.py
}
now() { echo "$(sed -n 's/^VERSION = "\(.*\)"/\1/p' /opt/srvbot/src/srvbot/__init__.py) $(/opt/srvbot/.venv/bin/pip list 2>/dev/null | sed -n 's/^psutil *//p') $(systemctl is-active srvbot)"; }
good='ready(); time.sleep(9999)'
next 1.0 7.2.2 "$good"; cp -R /srv/next/src/srvbot /opt/srvbot/src/
want 0 "обновлён" bash /srv/next/inst.sh update --force; is "$(now)" "1.0 7.2.2 active"
next 2.0 99.0 "$good"
want 1 "ничего не менял" bash /srv/next/inst.sh update; is "$(now)" "1.0 7.2.2 active"
next 2.0 7.1.0 'time.sleep(20); sys.exit(1)'
want 1 "откат выполнен" bash /srv/next/inst.sh update; is "$(now)" "1.0 7.2.2 active"
echo "-- установку оборвали посередине"
next 2.0 7.1.0 'time.sleep(9999)'
systemd-run --quiet --collect --unit=srvbot-selfupdate /bin/bash /srv/next/inst.sh update
for _ in $(seq 60); do grep -q '"2.0"' /opt/srvbot/src/srvbot/__init__.py && break; sleep 1; done
is "$(grep -c '"2.0"' /opt/srvbot/src/srvbot/__init__.py)" 1; sleep 2
systemctl stop srvbot-selfupdate; is "$(now)" "1.0 7.2.2 active"
echo "-- установщик убит, прежнюю версию возвращает служба, которая сработала бы при загрузке"
systemd-run --quiet --collect --unit=srvbot-selfupdate /bin/bash /srv/next/inst.sh update
for _ in $(seq 60); do grep -q '"2.0"' /opt/srvbot/src/srvbot/__init__.py && break; sleep 1; done; sleep 2
systemctl kill -s KILL srvbot-selfupdate; sleep 1
is "$(now)" "2.0 7.1.0 active"; is "$(systemctl is-enabled srvbot-recover)" enabled
want 0 "" systemctl start srvbot-recover; is "$(now)" "1.0 7.2.2 active"
want 1 "" test -e /etc/systemd/system/srvbot-recover.service
next 2.0 7.1.0 "$good"
want 0 "1.0 → 2.0" bash /srv/next/inst.sh update; is "$(now)" "2.0 7.1.0 active"
systemctl stop srvbot

echo; [ "$fails" = 0 ] && echo "ВСЁ РАБОТАЕТ" || { echo "ОШИБОК: $fails"; exit 1; }
