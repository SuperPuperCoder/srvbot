"""Настройки из окружения (на сервере — /etc/srvbot/config.env).

Ошибка в необязательной настройке не роняет бота: берётся значение по умолчанию и пишется
предупреждение. Без токена или админов бот не запускается и объясняет почему.
"""
import logging
import os
import re
import socket
from urllib.parse import urlsplit

log = logging.getLogger("srvbot")


def env_str(key, default=""):
    return os.environ.get(key, "").strip() or default


def env_int(key, default, lo, hi):
    raw = env_str(key)
    if not raw:
        return default
    if re.fullmatch(r"[0-9]{1,9}", raw) and lo <= int(raw) <= hi:
        return int(raw)
    log.warning("%s: нужно число %s–%s, беру %s", key, lo, hi, default)
    return default


def env_time(key, default):
    raw = env_str(key, default)
    if re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", raw):
        return raw
    log.warning("%s: нужно время ЧЧ:ММ, беру %s", key, default)
    return default


def parse_admins(raw):
    parts = [x for x in re.split(r"[,\s]+", raw.strip()) if x]
    bad = [x for x in parts if not re.fullmatch(r"[0-9]{1,15}", x)]
    if bad:
        raise SystemExit("ADMIN_IDS: ожидаются числа через запятую")
    if not parts:
        raise SystemExit("ADMIN_IDS не задан")
    return {int(x) for x in parts}


def parse_token(raw):
    if not re.fullmatch(r"[0-9]{6,12}:[A-Za-z0-9_-]{30,}", raw):
        raise SystemExit("BOT_TOKEN не задан или не похож на токен Telegram")
    return raw


def parse_units(raw):
    good = [u for u in raw.split() if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", u) and u != "srvbot"]
    if len(good) != len(raw.split()):
        log.warning("MANAGED_UNITS: недопустимые имена служб пропущены")
    return good


def parse_ai_url(raw):
    """Адрес API без хвоста /v1: SDK добавляет /v1/messages сам. Плохой адрес → "" (ИИ выключен)."""
    if not raw:
        return ""
    url = raw.rstrip("/")
    try:
        u = urlsplit(url)
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        ok = u.hostname and (u.scheme == "https" or (u.scheme == "http" and local)) \
            and not (u.username or u.password or u.query or u.fragment)
    except ValueError:
        ok = False
    if not ok:
        log.warning("AI_BASE_URL: нужен адрес вида https://host/v1 — ИИ выключен")
        return ""
    return url.removesuffix("/v1")


def parse_ai_key(raw):
    if raw and not re.fullmatch(r"[\x21-\x7e]{8,512}", raw):
        log.warning("AI_API_KEY: недопустимые символы или длина — ИИ выключен")
        return ""
    return raw


def parse_ai_model(raw, default):
    if re.fullmatch(r"[A-Za-z0-9._:/@-]{1,128}", raw):
        return raw
    log.warning("AI_MODEL: недопустимое имя, беру %s", default)
    return default


BOTS_D = "/etc/srvbot/bots.d"


def load_bots():
    """Реестр ботов /etc/srvbot/bots.d/<id>.conf (ведёт inst.sh): {id: {"title", "units"}}."""
    bots = {}
    try:
        names = sorted(os.listdir(BOTS_D))
    except OSError:
        return bots
    for n in names:
        if not re.fullmatch(r"[a-z0-9_-]{1,16}\.conf", n):
            continue
        conf = {}
        try:
            with open(os.path.join(BOTS_D, n), encoding="utf-8") as f:
                for line in f:
                    m = re.match(r'^([A-Z]+)="([^"]*)"', line)
                    if m:
                        conf[m[1]] = m[2]
        except OSError:
            continue
        units = [u for u in conf.get("UNITS", "").split() if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", u)]
        if units and conf.get("DIR", "").startswith("/"):
            bots[n[:-5]] = {"title": conf.get("TITLE") or n[:-5], "units": units}
    return bots


TOKEN = parse_token(env_str("BOT_TOKEN"))
ADMINS = parse_admins(env_str("ADMIN_IDS"))
PIN_HASH = env_str("TERMINAL_PIN_HASH")
BOTS = load_bots()
# Службы без PIN: выбор пользователя (bash inst.sh services) и боты из реестра
MANAGED = list(dict.fromkeys(parse_units(env_str("MANAGED_UNITS")) + [u for b in BOTS.values() for u in b["units"]]))
WATCH = list(dict.fromkeys(MANAGED + ["fail2ban"]))
DEPLOY = {k: b["title"] for k, b in BOTS.items()}
DISK_ALERT = env_int("DISK_ALERT", 90, 1, 100)
MEM_ALERT = env_int("MEM_ALERT", 90, 1, 100)
PANEL_PORT = str(env_int("PANEL_PORT", 0, 1, 65535) or "")   # пусто — веб-панели нет
REPORT_TIME = env_time("REPORT_TIME", "09:00")
NOTIFY_SSH = env_str("NOTIFY_SSH", "1") == "1"
TG_IPV6 = env_str("TG_IPV6", "auto").lower()

AI_DEFAULT_MODEL = "claude-sonnet-5-5"
AI_KEY = parse_ai_key(env_str("AI_API_KEY"))
AI_URL = parse_ai_url(env_str("AI_BASE_URL"))
if AI_KEY and not AI_URL:
    log.warning("AI_BASE_URL не задан или неверный — ИИ выключен, настрой: bash inst.sh ai")
AI_MODEL = parse_ai_model(env_str("AI_MODEL", AI_DEFAULT_MODEL), AI_DEFAULT_MODEL)
AI_TIMEOUT = env_int("AI_TIMEOUT", 180, 5, 600)

STATE_DIR = env_str("STATE_DIRECTORY", "/var/lib/srvbot")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
UPD_SUMMARY = "/var/lib/vps-autoupdate/last-run.txt"
REBOOT_FLAG = "/var/run/reboot-required"
REPO = "SuperPuperCoder/srvbot"   # откуда обновляется сам бот. Для своей копии поменяй и здесь, и в srvctl
SRVCTL = ["sudo", "-n", "/usr/local/sbin/srvctl"]
MCP_CMD = [*SRVCTL, "mcp"]   # srvctl запускает его от srvbot-mcp, без root: см. mcp.py
HOST = socket.gethostname()
SESSION_TTL = 15 * 60
EXEC_TIMEOUT = 120


def redact(text):
    """Убирает токен и ключ API из текста: requests пишет URL с токеном прямо в текст ошибки."""
    for secret in (TOKEN, AI_KEY):
        if secret:
            text = text.replace(secret, "***")
    return text
