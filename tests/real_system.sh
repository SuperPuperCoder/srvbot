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
  else echo "FAIL $* → код $rc, ждали $code и «$text»:"; sed 's/^/     /' <<< "$out"; fails=$((fails + 1)); fi
}
rule() { ufw status numbered | sed -nE "s/^\[ *$1\] +//p" | tr -s ' ' | sed 's/ $//'; }
is() { if [ "$1" = "$2" ]; then echo "ok   $1"; else echo "FAIL «$1», ждали «$2»"; fails=$((fails + 1)); fi; }

command -v ufw >/dev/null || { apt-get update -qq && apt-get install -y -qq ufw >/dev/null; }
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
want 4 "осталось для IPv6" srvctl ufwdel "$n"
ufw --force disable >/dev/null
want 4 "ВЫКЛЮЧЕН" srvctl ufwadd allow tcp 7071 any

echo "== службы"
unit() { printf '[Service]\nExecStart=%s\n%s\n' "$2" "${3:-}" > "/etc/systemd/system/$1.service"; systemctl daemon-reload; }
unit t-good "/bin/sleep 600"; unit t-bad "/bin/sh -c 'sleep 1; exit 1'"; unit t-loop "/bin/sh -c 'exit 1'" "Restart=always
RestartSec=5"
want 0 "состояние: active" srvctl svcany start t-good
want 1 "состояние: failed" srvctl svcany start t-bad
want 1 "состояние: activating" srvctl svcany start t-loop
want 0 "состояние: inactive" srvctl svcany stop t-good
systemctl stop t-loop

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
zip_of "main.py=$work # v2"
want 0 "RESULT ok" bash -c 'srvctl deploy demo < /tmp/new.zip'
is "$(cat /srv/demo/main.py)" "$work # v2"; is "$(stat -c %U /srv/demo/main.py)" demo
want 0 "RESULT ok" srvctl rollback demo "$(srvctl backups demo | tail -n 1 | cut -f1)"
is "$(cat /srv/demo/main.py)" "$work"

echo; [ "$fails" = 0 ] && echo "ВСЁ РАБОТАЕТ" || { echo "ОШИБОК: $fails"; exit 1; }
