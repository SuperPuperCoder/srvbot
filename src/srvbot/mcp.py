"""MCP-сервер: даёт ИИ доступ к этой машине по протоколу Model Context Protocol (stdio, JSON-RPC построчно).

Запускается отдельным пользователем srvbot-mcp без sudo, поэтому не импортирует остальной бот: токена и ключа
API у него нет. Настройки — /etc/srvbot/mcp.env, их пишет «bash inst.sh mcp»:

    MCP_MODE=read      off — выключен, read — только чтение, full — ещё запись файлов и команды
    MCP_DIRS=/var/www  папки, внутри которых можно читать (и писать в режиме full), через пробел
    MCP_LOGS=0         1 — можно читать журналы служб

Границы держатся на двух уровнях: права пользователя в системе и проверки ниже.
"""
import argparse
import fnmatch
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

CONF, POLICY = "/etc/srvbot/mcp.env", "/etc/srvbot/policy"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_OUT = 20_000
MAX_FILE = 2_000_000
KEEP_COPIES = 5       # прошлых версий каждого файла
MAX_RAW = 1_000_000   # сколько вывода программы держим в памяти
CMD_TIMEOUT = 60
FORBIDDEN_ROOTS = ("/proc", "/sys", "/dev", "/run", "/etc/srvbot")
# Файлы с секретами закрыты всегда, даже если лежат в разрешённой папке
SECRET_NAMES = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "*.session", "id_rsa*", "id_ed25519*",
                "id_ecdsa*", "shadow", "shadow-", "gshadow", "gshadow-", ".netrc", ".envrc", ".my.cnf", "*htpasswd",
                "kubeconfig*", ".pgpass", ".git-credentials", ".npmrc", ".pypirc",
                ".*_history", "credentials*", "secrets*")
# Копия секретного файла — тоже секрет: config.env.bak-20260101-120000, .env~, server.key.old
COPY_SUFFIX = re.compile(r"(~|\.(bak|old|orig|save|copy|tmp|swp|mcp-bak|\d+)([-_.]?\d[\d-]*)?)$")
SECRET_DIRS = (".ssh", ".gnupg", ".aws", ".kube", ".docker", "secrets", "credentials")
# Начало имени не ищем, а длину остатка ограничиваем: иначе строка в мегабайт без пробелов вешает процесс
SECRET_KEY = (r"((?:password|passwd|passphrase|pwd|_pass|\bpass|secret|token(?!iz)|api_?key|private_?key|access_?key|authorization"
              r"|(?:encryption|signing|master|account|storage|service|app|jwt)_?key|\bcookie|(?<![^\W_])creds(?!_?store)|пароль)[\w-]{0,64}")
SHORT_KEY = r"(?<![^\W_])(?:pin|psw)(?:_(?:code|hash))?"
# Готовую метку берём без соседних скобок и запятых: повторный проход не должен ничего менять
VALUE = r"""(\[скрыто\](?=[\s,}\]]|\Z)|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|\S+)"""
# max_tokens: 4096 и password_min_length: 8 — ограничения, а не секреты
LIMIT_NAME = re.compile(r"(?:^|[_-])(?:max|min|num|total|MAX|MIN|NUM|TOTAL)(?=[_-]|[A-Z][a-z])"
                        r"|(?i:(?:length|len|size|count|limit|ttl|timeout|expiry|expires?(?:_in)?|lifetime|rounds|attempts|days|hours"
                        r"|minutes|seconds|enabled|required))$")
LIMIT_VALUE = re.compile(r"(?i)[\"']?(?:\d{1,9}|true|false)[\"']?[,;})\]]*")


def _hide_value(m):
    if LIMIT_VALUE.fullmatch(m[2]):
        start = re.search(r"[\w-]*\Z", m.string[max(0, m.start() - 40):m.start()])[0]
        if LIMIT_NAME.search(start + re.match(r"[\w-]*", m[1])[0]):
            return m[0]
    return m[1] + "[скрыто]"


def _hide_lines(m):   # переводы строк оставляем: номера строк в файле не должны съехать
    return m[1] + "[скрыто]" + "\n" * m[2].count("\n")


# между полями name и value бывает комментарий
GAP = r"(?:[\s,;]|#[^\n]{0,200}(?=\n)){1,200}"
HTPASSWD = r"(?:[ \t]+(?:-C[ \t]*\d{1,2}|-[A-Za-z0-9]{1,12})){1,6}"
SECRET_TEXT = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[скрыт ключ]"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}"), "[скрыт токен]"),
    (re.compile(r"\b(sk|ghp|gho|github_pat|glpat|xox[abp])[-_][A-Za-z0-9_-]{16,}"), "[скрыт токен]"),
    # текст в тройных кавычках и список — целиком, даже многострочные
    (re.compile("(?i)" + SECRET_KEY + r"""["']?[ \t]*[=:][ \t]*)[rbfu]{0,2}(\"{3}(?:[^"]|"(?!"")){0,20000}(?:\"{3})?|'{3}(?:[^']|'(?!'')){0,20000}(?:'{3})?)"""),
     _hide_lines),
    (re.compile("(?i)" + SECRET_KEY + r"""["']?[ \t]*[=:][ \t]*)\[(?![ \t]*\])"""
                r"""((?:"(?:[^"\\]|\\.){0,2000}"?|'(?:[^'\\]|\\.){0,2000}'?|\[[^\]]{0,2000}\]?|[^\]\["']{1,2000}){0,5000}\]?)"""),
     _hide_lines),
    # Kubernetes, Terraform, ECS: имя и значение — соседние поля, в любом порядке
    (re.compile(r"""(?i)(\bname["']?[ \t]*[:=][ \t]*["']?[\w.-]{0,64}?(?:""" + SECRET_KEY + ")|" + SHORT_KEY
                + r""")["']?""" + GAP + r"""["']?value["']?[ \t]*[:=][ \t]*)(?![|>][-+0-9]{0,2}[ \t\r]*(?:\n|\Z))""" + VALUE), r"\1[скрыто]"),
    (re.compile(r"""(?i)(\bvalue["']?[ \t]*[:=][ \t]*)("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|[^\s,;"']{1,2000})"""
                r"""(?=""" + GAP + r"""["']?name["']?[ \t]*[:=][ \t]*["']?[\w.-]{0,64}?(?:""" + SECRET_KEY + ")|" + SHORT_KEY + "))"), r"\1[скрыто]"),
    # «|» и «>» в конце строки — не значение, а знак YAML: само значение ниже, его скрывает _hide_blocks
    (re.compile("(?i)" + SECRET_KEY + r"""["']?[ \t]*(?:[=:]|,(?=[ \t]*["'])(?![ \t]*["'][\w-]{1,64}["'][ \t]*:))[ \t]*)(?![|>][-+0-9]{0,2}[ \t\r]*(?:\n|\Z)|\[[ \t]*\](?:[\s,}]|\Z))"""
                r"(?:(?:bearer|basic)[ \t]+)?" + VALUE), _hide_value),
    # короткие имена — только отдельным словом или после «_»: PINNED, SPIN и ping ни при чём
    (re.compile(r"(?i)(" + SHORT_KEY + r"""["']?[ \t]*[=:](?!=)[ \t]*)(?![|>][-+0-9]{0,2}[ \t\r]*(?:\n|\Z))""" + VALUE), r"\1[скрыто]"),
    (re.compile(r"(?i)((?<!--)--[\w-]{0,40}?(?:password|passwd|secret|token|api-?key)[ \t]+)[^\s-]\S*"), r"\1[скрыто]"),
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,30}://[^\s:/@]*:)[^\s/]+@"), r"\1[скрыто]@"),
    (re.compile(r"(?i)(<[\w:-]{0,40}?(?:password|passwd|secret|token|api-?key)[\w-]{0,40}>)[^<\n]+"), r"\1[скрыто]"),
    (re.compile(r"(?i)(\bidentified[ \t]+by[ \t]+)('[^'\n]*'|\"[^\"\n]*\")"), r"\1[скрыто]"),
    # пароль прямо в команде: mysql -pПАРОЛЬ, curl -u имя:ПАРОЛЬ; в настройках redis: requirepass ПАРОЛЬ
    # у mysql после «-p » идёт имя базы, а у sshpass — сам пароль
    (re.compile(r"(\bsshpass(?:[ \t]+(?:-v|-P[ \t]*\S{1,100})){0,3}[ \t]+-p[ \t]*)" + VALUE), r"\1[скрыто]"),
    # htpasswd -b файл имя ПАРОЛЬ, а с ключом -n файла нет
    (re.compile(r"(\bhtpasswd(?=[^\n]{0,100}[ \t]-\w{0,10}b)(?![^\n]{0,100}[ \t]-\w{0,10}n)" + HTPASSWD + r"(?:[ \t]+[^\s-]\S{0,300}){2}[ \t]+)" + VALUE),
     r"\1[скрыто]"),
    (re.compile(r"(\bhtpasswd(?=[^\n]{0,100}[ \t]-\w{0,10}b)(?=[^\n]{0,100}[ \t]-\w{0,10}n)" + HTPASSWD + r"[ \t]+[^\s-]\S{0,300}[ \t]+)" + VALUE),
     r"\1[скрыто]"),
    (re.compile(r"(\b(?:echo|printf)[ \t]+)[^\n|]{1,200}(?=\|[ \t]*(?:sudo[ \t]+)?(?:/\S{1,40}/)?"
                r"(?:passwd\b[^\n|]{0,100}--stdin|chpasswd\b|sudo[ \t]+-S|\w+[ \t]+login\b[^\n|]{0,200}--password-stdin))"), r"\1[скрыто] "),
    (re.compile(r"(\b(?:docker|podman)[ \t]+login\b[^\n]{0,200}?\s-p[ \t]*)" + VALUE), r"\1[скрыто]"),
    # строка настроек «password слово». Только слово целиком в строке: обычные фразы и «password required …» в PAM не трогаем
    (re.compile(r"(?m)^([ \t]*(?:password|passwd|passphrase|secret|psk)[ \t]+)(?![=:|>])" + VALUE + r"(?=[ \t]*;?[ \t\r]*$)"), r"\1[скрыто]"),
    (re.compile(r"(\blogin[ \t]+\S{1,100}[ \t]+password[ \t]+)" + VALUE), r"\1[скрыто]"),
    (re.compile(r"(\bredis-cli\b[^\n]{0,100}?\s(?:-a|--pass)[ \t]+)" + VALUE), r"\1[скрыто]"),
    (re.compile(r"(?m)^([ \t]*(?:[\w.:-]{1,60}>[ \t]*)?AUTH[ \t]+)\S+(?:[ \t]+\S+)?(?=[ \t\r]*$)"), r"\1[скрыто]"),
    (re.compile(r"(\b(?:hooks\.slack\.com/(?:services|workflows|triggers)|discord(?:app)?\.com/api/webhooks)/)[^\s\"'<>)]+"), r"\1[скрыто]"),
    (re.compile(r"(\b(?:mysql|mysqldump|mysqladmin|mariadb|mariadb-dump)\b[^\n]{0,100}?\s-p)[^\s]+"), r"\1[скрыто]"),
    (re.compile(r"(\bcurl\b[^\n]{0,100}?\s(?:-u|--user)[ \t]*[^\s:]{1,100}:)\S+"), r"\1[скрыто]"),
    (re.compile(r"(?im)^([ \t]*(?:requirepass|masterauth)[ \t]+)\S+"), r"\1[скрыто]"),
    (re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"), "[скрыт токен]"),
    (re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+"), "[скрыт токен]"),
)
HIDDEN = re.compile(r"\[скрыт[^\]\n]*\]", re.I)   # метки, которые hide_secrets ставит вместо секретов
UNIT = re.compile(r"[A-Za-z0-9_.@-]{1,64}")


class ToolError(Exception):
    """Причина отказа, которую увидит модель."""


def load_conf(path=CONF, policy=POLICY):
    """Любая неясность в настройках трактуется в сторону меньшего доступа."""
    raw = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                k, eq, v = line.strip().partition("=")
                if eq and not k.startswith("#"):
                    raw[k] = v.strip()
    except (OSError, UnicodeDecodeError):
        pass
    mode = raw.get("MCP_MODE", "off")
    if mode not in ("read", "full"):
        mode = "off"
    if mode == "full":   # общий рубильник ALLOW_ADMIN=0 действует и на ИИ
        try:
            with open(policy, encoding="utf-8") as f:
                admin = any(line.strip() == "ALLOW_ADMIN=1" for line in f)
        except (OSError, UnicodeDecodeError):
            admin = False
        mode = "full" if admin else "read"
    dirs = []
    for d in raw.get("MCP_DIRS", "").split():
        real = os.path.realpath(d)
        if os.path.isabs(d) and os.path.dirname(real) != real and not any(inside(real, r) for r in FORBIDDEN_ROOTS):
            dirs.append(real)
    return {"mode": mode, "dirs": dirs, "logs": raw.get("MCP_LOGS") == "1"}


def inside(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:   # разные диски
        return False


BLOCK_HEAD = re.compile(r":[ \t]*(?:[!&][^\s:]{1,40}[ \t]+){0,2}([|>][-+0-9]{0,2})?[ \t]*(?:(?<=[ \t])#.*)?\r?$")
BLOCK_KEY = re.compile("(?i)(?:" + SECRET_KEY + ")|" + SHORT_KEY + r""")["']?[ \t]*$""")
YAML_KEY = re.compile(r"""([ \t]*(?:-[ \t]+)*)["']?([\w.-]+)["']?[ \t]*""")
NAME_LINE = re.compile(r"""(?i)[ \t]*(?:-[ \t]+)?["']?name["']?[ \t]*:[ \t]*["']?[\w.-]{0,64}?(?:""" + SECRET_KEY + ")|" + SHORT_KEY + r""")["']?[ \t]*(?:#.*)?\r?""")
VALUE_KEY = re.compile(r"""[ \t]*(?:-[ \t]+)?["']?value["']?[ \t]*""")
YAML_PAIR = re.compile(r"""(?:-[ \t]+)*["']?[\w.-]{1,100}["']?[ \t]*:(?:\s|$)""")


def _hide_blocks(text):
    """Значение под ключом: «password: |» или просто «password:», а сам пароль на следующих строках с отступом.

    Не трогаем вложенные настройки (token: → ttl: 30, их строки проверяются сами) и список под словом «secrets»:
    в docker compose там имена, а не пароли. Число строк не меняется."""
    lines = text.split("\n")

    def indent(s):
        return len(s) - len(s.lstrip(" \t"))
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        head = BLOCK_HEAD.search(line) if len(line) <= 400 and ":" in line else None
        if not head:
            continue
        # «- name: DB_PASSWORD», а под ним «value: |»
        named = False
        if VALUE_KEY.fullmatch(line[:head.start()]):
            up = i - 2
            while up > max(0, i - 20) and lines[up].strip()[:1] in ("", "#"):
                up -= 1
            named = up >= 0 and len(lines[up]) <= 400 and NAME_LINE.fullmatch(lines[up])
        if not named and not BLOCK_KEY.search(line[:head.start()]):
            continue
        key = YAML_KEY.fullmatch(line[:head.start()])
        if not key and not head[1]:   # обычная фраза с двоеточием в конце
            continue
        base = len(key[1]) if key else indent(line)
        first = i
        while first < len(lines) and (not lines[first].strip() or not head[1] and lines[first].lstrip().startswith("#")):
            first += 1
        if first == len(lines):
            continue
        body, start = lines[first].strip(), indent(lines[first])
        is_list = not head[1] and re.match(r"-\s", body) is not None
        if start < base or start == base and not is_list:
            continue
        if not head[1] and (YAML_PAIR.match(body) or is_list and key[2].lower() == "secrets"):
            continue
        while i < len(lines):
            s = lines[i].strip()
            if s and i >= first and not (indent(lines[i]) > base or is_list and indent(lines[i]) == base and re.match(r"-\s", s)):
                break
            if s:
                sign = "- " if is_list and s.startswith("- ") else "# " if not head[1] and s.startswith("#") else ""
                lines[i] = lines[i][:indent(lines[i])] + sign + "[скрыто]" \
                    + ("\r" if lines[i].endswith("\r") else "")
            i += 1
    return "\n".join(lines)


def hide_secrets(text):
    text = _hide_blocks(text)
    for rx, repl in SECRET_TEXT:
        text = rx.sub(repl, text)
    return text


def no_marks(text, before=""):
    """Модель видит метку вместо пароля. Запиши она метку в файл — настоящий пароль пропал бы."""
    if len(HIDDEN.findall(text)) > len(HIDDEN.findall(before)):
        raise ToolError("в тексте есть метка [скрыто]: на её месте настоящий секрет, которого ты не видишь, и он был бы затёрт. "
                        "Меняй только нужные строки через edit_file, а строку с секретом не трогай")


def clip(text, limit=MAX_OUT):
    return text if len(text) <= limit else text[:limit] + f"\n… обрезано, всего символов: {len(text)}"


def is_secret(path):
    parts = path.replace("\\", "/").lower().split("/")
    name, names = parts[-1], [parts[-1]]
    while (shorter := COPY_SUFFIX.sub("", name)) not in ("", name):
        name = shorter
        names.append(name)
    if any(p in SECRET_DIRS for p in parts):
        return True
    # страница сайта credentials.html — не хранилище паролей, а вот её копия или заметки secrets.md остаются закрыты
    page = names[0].startswith(("secrets", "credentials")) and names[0].endswith((".html", ".css", ".scss"))
    return any(fnmatch.fnmatchcase(n, rx) for n in names for rx in SECRET_NAMES if not (page and rx in ("credentials*", "secrets*")))


class Host:
    """Инструменты. Каждый метод возвращает текст или бросает ToolError."""

    def __init__(self, conf):
        self.conf = conf

    # ---- проверка путей
    def _check(self, real):
        if not any(inside(real, d) for d in self.conf["dirs"]) or any(inside(real, r) for r in FORBIDDEN_ROOTS):
            raise ToolError("путь вне разрешённых папок: " + (", ".join(self.conf["dirs"]) or "ни одна не задана"))
        if is_secret(real):
            raise ToolError("файл может содержать секреты, доступ закрыт")
        return real

    def _path(self, path):
        if "\0" in path or not os.path.isabs(path):
            raise ToolError("нужен полный путь")
        return self._check(os.path.realpath(path))   # ссылка наружу раскрывается здесь и отклоняется

    def _open(self, path):
        real = self._path(path)
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        try:
            if os.path.exists(f"/proc/self/fd/{fd}"):   # папку могли подменить между проверкой и открытием
                self._check(os.path.realpath(f"/proc/self/fd/{fd}"))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ToolError("это не обычный файл")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise

    # ---- чтение
    def list_dir(self, path=""):
        if not path:
            return "Разрешённые папки:\n" + ("\n".join(self.conf["dirs"]) or "ни одна не задана")
        rows = []
        with os.scandir(self._path(path)) as it:
            for e in sorted(it, key=lambda e: e.name)[:500]:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                kind = "ссылка" if e.is_symlink() else "папка" if e.is_dir(follow_symlinks=False) else f"{st.st_size} Б"
                rows.append(f"{e.name}\t{kind}\t{time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}")
        return "\n".join(rows) or "пусто"

    def read_file(self, path, offset=1, limit=400):
        with self._open(path) as f:
            size = os.fstat(f.fileno()).st_size
            data = f.read(MAX_FILE)
        if b"\0" in data[:4096]:
            raise ToolError(f"двоичный файл, {size} Б")
        lines = hide_secrets(data.decode("utf-8", "replace")).splitlines()
        part = lines[offset - 1:offset - 1 + limit]
        if not part:
            return f"{path}: строк всего {len(lines)}, с {offset}-й ничего нет"
        head = f"{path}: строки {offset}–{offset - 1 + len(part)} из {len(lines)}"
        return head + (f" (прочитано только начало, файл {size} Б)" if size > MAX_FILE else "") + "\n" + "\n".join(part)

    def search(self, path, text):
        found, files, stop = [], 0, time.monotonic() + 20
        for root, dirs, names in os.walk(self._path(path)):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "venv", "__pycache__", *SECRET_DIRS)]
            for n in names:
                if files >= 5000 or len(found) >= 100 or time.monotonic() > stop:
                    return "\n".join(found) + "\n… поиск остановлен по лимиту, уточни папку"
                files += 1
                p = os.path.join(root, n)
                try:
                    with self._open(p) as f:
                        data = f.read(MAX_FILE)
                except (ToolError, OSError):
                    continue
                if b"\0" in data[:4096]:
                    continue
                for i, line in enumerate(hide_secrets(data.decode("utf-8", "replace")).splitlines(), 1):
                    if text.lower() in line.lower():
                        found.append(f"{p}:{i}: {line.strip()[:200]}")
                        if len(found) >= 100:
                            break
        return "\n".join(found) or "ничего не найдено"

    def host_status(self):
        out = []
        for name, path, keep in (("Система", "/etc/os-release", ("PRETTY_NAME",)), ("Память", "/proc/meminfo",
                                 ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")), ("Аптайм", "/proc/uptime", None)):
            try:
                with open(path, encoding="utf-8") as f:
                    rows = [" ".join(line.split()) for line in f if keep is None or line.startswith(keep)]
                out.append(f"{name}: " + "; ".join(rows))
            except OSError:
                continue
        if hasattr(os, "getloadavg"):
            out.append("Нагрузка: " + " ".join(f"{x:.2f}" for x in os.getloadavg()) + f", ядер {os.cpu_count()}")
        for d in dict.fromkeys(["/", *self.conf["dirs"]]):
            try:
                u = shutil.disk_usage(d)
                out.append(f"Диск {d}: занято {u.used / u.total:.0%}, свободно {u.free / 2 ** 30:.1f} ГиБ")
            except OSError:
                continue
        return "\n".join(out)

    def service_status(self, unit=""):
        if not unit:
            return self._run(["systemctl", "list-units", "--type=service", "--state=running,failed", "--no-pager", "--plain", "--no-legend"])
        return self._run(["systemctl", "show", "-p", "Id,Description,ActiveState,SubState,NRestarts,ActiveEnterTimestamp,MemoryCurrent",
                          "--", self._unit(unit)])

    def service_logs(self, unit, lines=100):
        return self._run(["journalctl", "-u", self._unit(unit), "-n", str(lines), "--no-pager", "-o", "short-iso"])

    # ---- изменения (только режим full)
    def write_file(self, path, content):
        real = self._path(path)
        before = self._before(path) if os.path.exists(real) else None
        no_marks(content, (before or b"").decode("utf-8", "replace"))
        return self._replace(real, before, content.encode("utf-8"))

    def edit_file(self, path, old, new):
        real, before = self._path(path), self._before(path)
        no_marks(old + new)
        try:
            text = before.decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError("файл не в UTF-8, править его нельзя") from None
        if "\r\n" in text:   # read_file показывает строки без \r
            old, new = (s.replace("\r\n", "\n").replace("\n", "\r\n") for s in (old, new))
        # ищем и в тексте без секретов: иначе ответ «найдено» позволял бы подбирать пароль
        shown = hide_secrets(text)
        if not old or old not in shown:
            raise ToolError("такого фрагмента в файле нет, перечитай файл")
        if text.count(old) != 1:
            raise ToolError("фрагмент встречается несколько раз, возьми больше соседних строк")
        result = text.replace(old, new)
        # переименовав «password =» во что-то безобидное, модель увидела бы сам пароль
        if hide_secrets(hide_secrets(result)) != hide_secrets(shown.replace(old, new)):
            raise ToolError("после такой правки скрытый секрет стал бы виден, измени строку с секретом вручную")
        return self._replace(real, before, result.encode("utf-8"))

    def _before(self, path):
        with self._open(path) as f:
            data = f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ToolError("файл слишком большой для правки")
        return data

    def _replace(self, real, before, data):
        copy = self._backup(real, before) if before is not None else ""
        if not self._swap(real, data, before is None):
            self._overwrite(real, data, before)
        return f"записано байт: {len(data)}" + (f", прежняя версия: {copy}" if copy else "")

    @staticmethod
    def _create(path, data, mode):
        """Новый файл, сразу на диск. O_EXCL не даст писать по подложенной ссылке."""
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode), "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    def _backup(self, real, data):
        """Прошлая версия рядом. Имя с точкой: «include sites-enabled/*» в nginx такой файл не подхватит."""
        folder, name = os.path.split(real)
        prefix = ("" if name.startswith(".") else ".") + name + ".mcp-bak-"
        for _ in range(100):
            now = time.time_ns() // 1000   # с микросекундами: имена копий всегда идут по порядку
            copy = os.path.join(folder, prefix + time.strftime("%Y%m%d-%H%M%S", time.localtime(now // 10**6)) + f"-{now % 10**6:06}")
            try:
                self._create(copy, data, stat.S_IMODE(os.stat(real).st_mode) & 0o640)
                break
            except FileExistsError:
                time.sleep(0.01)
        else:
            raise ToolError("слишком много правок подряд, подожди секунду")
        rx = re.compile(re.escape(prefix) + r"\d{8}-\d{6}-\d{6}")
        for old in sorted(n for n in os.listdir(folder) if rx.fullmatch(n))[:-KEEP_COPIES]:
            os.unlink(os.path.join(folder, old))
        return copy

    def _swap(self, real, data, new):
        """Пишет рядом и подменяет разом: сбой не оставит обрезанный файл. False — подмена сменила бы владельца или права."""
        folder, st = os.path.dirname(real), None if new else os.stat(real)
        if st and hasattr(os, "geteuid") and (st.st_uid != os.geteuid() or st.st_nlink > 1 or not os.access(folder, os.W_OK)):
            return False
        tmp = os.path.join(folder, f".mcp-{secrets.token_hex(8)}.tmp")
        try:
            self._create(tmp, data, 0o600 if st else 0o640)
            if st:
                try:
                    self._copy_access(real, tmp, st)
                except OSError:
                    return False
            os.replace(tmp, real)
            return True
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)

    @staticmethod
    def _copy_access(real, tmp, st):
        if hasattr(os, "chown") and os.stat(tmp).st_gid != st.st_gid:
            os.chown(tmp, -1, st.st_gid)
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
        acl = "system.posix_acl_access"
        if hasattr(os, "listxattr") and acl in os.listxattr(real):
            os.setxattr(tmp, acl, os.getxattr(real, acl))

    @staticmethod
    def _overwrite(real, data, before):
        """Чужой файл меняем на месте, чтобы владелец не сменился. Не вышло — возвращаем прежнее содержимое."""
        fd = os.open(real, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "wb", buffering=0) as f:
            def put(content):
                f.seek(0)
                view = memoryview(content)
                while view:
                    view = view[f.write(view):]
                f.truncate()
                os.fsync(f.fileno())
            try:
                put(data)
            except OSError:
                put(before)
                raise

    def run_command(self, command):
        no_marks(command)
        return self._run(["/bin/bash", "-c", command], CMD_TIMEOUT)

    @staticmethod
    def _unit(unit):
        if not UNIT.fullmatch(unit) or unit.startswith("-"):
            raise ToolError("недопустимое имя службы")
        return unit

    def _run(self, cmd, timeout=20):
        env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/nonexistent"}
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                             cwd=(self.conf["dirs"] or ["/"])[0], start_new_session=True)
        out, end = bytearray(), time.monotonic() + timeout

        def read():
            while len(out) < MAX_RAW and (chunk := p.stdout.read1(65536)):
                out.extend(chunk)
        # Читаем в потоке: процесс, ушедший в фон, может держать вывод открытым и после остановки остальных
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(timeout)
        late, flood = reader.is_alive(), len(out) >= MAX_RAW
        if not late and not flood:
            try:
                p.wait(max(0.1, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                late = True
        if late or flood:
            self._kill(p)
        if late:
            raise ToolError(f"не завершилось за {timeout} с, остановлено")
        p.stdout.close()
        text = hide_secrets(out.decode("utf-8", "replace")).strip() or "(пустой вывод)"
        if flood:
            return f"вывода больше {MAX_RAW // 1000} КБ, команда остановлена\n{text}"
        return (f"код возврата {p.returncode}\n" if p.returncode else "") + text

    @staticmethod
    def _kill(p):
        if hasattr(os, "killpg"):
            try:
                os.killpg(p.pid, signal.SIGKILL)   # вместе с дочерними процессами
            except ProcessLookupError:
                pass
        else:
            p.kill()
        p.wait()


def _tool(name, about, props=None, required=(), ro=True):
    return {"name": name, "description": about, "annotations": {"readOnlyHint": ro, "destructiveHint": not ro},
            "inputSchema": {"type": "object", "properties": props or {}, "required": list(required), "additionalProperties": False}}


def _s(about, size=4096):
    return {"type": "string", "description": about, "maxLength": size}


def _i(about, hi):
    return {"type": "integer", "description": about, "minimum": 1, "maximum": hi}


READ_TOOLS = (
    _tool("host_status", "Состояние сервера: система, память, нагрузка, диски"),
    _tool("service_status", "Состояние службы systemd; без имени — список работающих и упавших", {"unit": _s("имя службы", 64)}),
    _tool("list_dir", "Содержимое папки; без пути — список разрешённых папок", {"path": _s("полный путь")}),
    _tool("read_file", "Прочитать текстовый файл по строкам", {"path": _s("полный путь"), "offset": _i("первая строка", 10 ** 7),
          "limit": _i("сколько строк", 2000)}, ["path"]),
    _tool("search", "Найти текст в файлах папки", {"path": _s("полный путь к папке"), "text": _s("что искать", 200)}, ["path", "text"]),
)
LOG_TOOL = _tool("service_logs", "Последние строки журнала службы", {"unit": _s("имя службы", 64), "lines": _i("сколько строк", 500)},
                 ["unit"])
FULL_TOOLS = (
    _tool("edit_file", "Заменить один фрагмент текстового файла; прежняя версия сохраняется рядом. Для правки существующего файла "
          "используй это: скрытые секреты останутся на месте", {"path": _s("полный путь"),
          "old": _s("фрагмент как в файле, встречается ровно один раз", 100_000), "new": _s("чем заменить", 100_000)},
          ["path", "old", "new"], ro=False),
    _tool("write_file", "Записать файл целиком, лучше для новых файлов; прежняя версия сохраняется рядом", {"path": _s("полный путь"),
          "content": _s("новое содержимое", 500_000)}, ["path", "content"], ro=False),
    _tool("run_command", "Выполнить команду bash без прав root", {"command": _s("команда")}, ["command"], ro=False),
)


def tools_for(conf):
    if conf["mode"] == "off":
        return {}
    tools = [*READ_TOOLS, *([LOG_TOOL] if conf["logs"] else []), *(FULL_TOOLS if conf["mode"] == "full" else [])]
    return {t["name"]: t for t in tools}


def check_args(schema, args):
    if not isinstance(args, dict):
        raise ToolError("аргументы должны быть объектом")
    props = schema["properties"]
    if extra := set(args) - set(props):
        raise ToolError("неизвестные аргументы: " + ", ".join(sorted(map(str, extra))))
    if missing := [k for k in schema["required"] if k not in args]:
        raise ToolError("не хватает аргументов: " + ", ".join(missing))
    for k, v in args.items():
        p = props[k]
        if p["type"] == "string" and not (isinstance(v, str) and len(v) <= p["maxLength"]):
            raise ToolError(f"{k}: нужна строка до {p['maxLength']} символов")
        if p["type"] == "integer" and not (type(v) is int and p["minimum"] <= v <= p["maximum"]):
            raise ToolError(f"{k}: нужно целое число {p['minimum']}–{p['maximum']}")
    return args


class Server:
    def __init__(self, conf):
        self.tools, self.host = tools_for(conf), Host(conf)

    def call(self, name, args):
        try:
            text, bad = clip(getattr(self.host, name)(**check_args(self.tools[name]["inputSchema"], args))), False
        except ToolError as e:
            text, bad = str(e), True
        except PermissionError:
            text, bad = "нет прав: пользователю srvbot-mcp этот путь закрыт", True
        except (OSError, ValueError) as e:
            text, bad = f"не получилось: {getattr(e, 'strerror', None) or e}", True
        return {"content": [{"type": "text", "text": text}], "isError": bad}

    def handle(self, m):
        """Запрос → ответ; уведомление → None."""
        if not isinstance(m, dict) or not isinstance(m.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        if "id" not in m:
            return None
        method, p = m["method"], m.get("params") if isinstance(m.get("params"), dict) else {}
        reply = {"jsonrpc": "2.0", "id": m["id"]}
        if method == "initialize":
            v = p.get("protocolVersion")
            reply["result"] = {"protocolVersion": v if v in PROTOCOLS else PROTOCOLS[0], "capabilities": {"tools": {}},
                               "serverInfo": {"name": "srvbot", "version": "1"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": list(self.tools.values())}
        elif method == "tools/call" and isinstance(p.get("name"), str) and p["name"] in self.tools:
            reply["result"] = self.call(p["name"], p.get("arguments") or {})
        elif method == "tools/call":
            reply["error"] = {"code": -32602, "message": "Unknown tool"}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        return reply


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--conf", default=CONF)
    ap.add_argument("--policy", default=POLICY)
    a = ap.parse_args()
    srv = Server(load_conf(a.conf, a.policy))
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        try:
            out = srv.handle(json.loads(line))
        except (ValueError, RecursionError):
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if out is not None:
            sys.stdout.buffer.write(json.dumps(out).encode() + b"\n")   # ASCII: кодировка терминала не важна
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
