"""Проверка всего, что приходит снаружи: данные кнопок, текст пользователя.

Конвертер получает строку и возвращает готовое значение либо бросает BadInput
с понятным текстом. Роутер применяет их к каждому аргументу до вызова обработчика.
"""
import ipaddress
import posixpath
import re
from urllib.parse import urlsplit

HOST_RX = re.compile(r"(?!-)[A-Za-z0-9._:-]{1,253}")
TIME_RX = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


class BadInput(ValueError):
    """Неверные данные. back — кнопка (текст, данные), куда вернуться."""

    def __init__(self, text, back=None):
        super().__init__(text)
        self.back = back


# ---- конвертеры аргументов кнопок
def choice(*allowed):
    def conv(v):
        if v not in allowed:
            raise BadInput("Неизвестное действие.")
        return v
    return conv


def integer(lo=0, hi=10 ** 9):
    def conv(v):
        if not re.fullmatch(r"[0-9]{1,10}", v) or not lo <= int(v) <= hi:
            raise BadInput("Неверное число.")
        return int(v)
    return conv


def matches(rx, text="Неверные данные."):
    rx = re.compile(rx)

    def conv(v):
        if not rx.fullmatch(v):
            raise BadInput(text)
        return v
    return conv


def optional(conv, default):
    """Аргумент можно не указывать. Допустимо только для последних аргументов."""
    def inner(v):
        return conv(v)
    inner.default = default
    return inner


# ---- текст пользователя
def _site(text):
    """'https://Пример.рф:8443/путь' → (хост, порт или None): адреса часто копируют из браузера целиком."""
    port = None
    try:
        if "://" in text:
            u = urlsplit(text)
            text, port = u.hostname or "", u.port
            port = {"http": 80, "https": 443}.get(u.scheme) if port is None else port_ok(str(port))
        else:
            text = text.partition("/")[0]
            if text.count(":") == 1:
                text, _, p = text.partition(":")
                port = port_ok(p)
        if not text.isascii():
            text = text.encode("idna").decode()
    except (UnicodeError, ValueError) as e:
        if isinstance(e, BadInput):
            raise
        raise BadInput("недопустимый адрес") from None
    if not HOST_RX.fullmatch(text):
        raise BadInput("недопустимое имя хоста")
    return text, port


def host_ok(h):
    return _site(h)[0]


def port_ok(p):
    if not re.fullmatch(r"[0-9]{1,5}", p) or not 0 < int(p) < 65536:
        raise BadInput("порт: число 1–65535")
    return int(p)


def host_port(text, default=None):
    """'example.com 443', 'example.com:443' или ссылка → (host, port). Без default порт обязателен."""
    p = text.split()
    if len(p) == 2:
        return host_ok(p[0]), port_ok(p[1])
    host, port = _site(p[0]) if len(p) == 1 else ("", None)
    if not host or not (port or default):
        raise BadInput("нужно: хост порт")
    return host, port or default


def network(text):
    """IP или подсеть → нормализованная строка."""
    try:
        return str(ipaddress.ip_network(text.strip(), strict=False))
    except ValueError:
        raise BadInput("это не похоже на IP-адрес") from None


def parse_rule_input(text):
    """'8443', '8443/udp', '1000:2000/tcp 1.2.3.4', '22 10.0.0.0/8' → (proto, port, src)."""
    parts = text.split()
    if not parts or len(parts) > 2:
        raise BadInput("формат: порт[/tcp|udp] [IP]")
    port, slash, proto = parts[0].partition("/")
    proto = proto.lower() if slash else "any"
    if proto not in ("tcp", "udp", "any"):
        raise BadInput("протокол: tcp или udp")
    ends = port.split(":")
    if len(ends) > 2:
        raise BadInput("порт: число 1–65535 или диапазон 1000:2000")
    nums = [port_ok(x) for x in ends]
    if len(nums) == 2:
        if nums[0] >= nums[1]:
            raise BadInput("диапазон: первый порт должен быть меньше второго")
        if proto == "any":
            proto = "tcp"
    return proto, port, network(parts[1]) if len(parts) == 2 else "any"


def path_ok(p):
    """Нормализует путь; отсекает переводы строк, нулевые байты и слишком длинные пути."""
    p = p.strip()
    if any(ord(c) < 32 for c in p) or len(p) > 1024:
        raise BadInput("недопустимый путь")
    return norm(p)


def norm(p):
    return posixpath.normpath("/" + p.strip().lstrip("/")) if p.strip() else "/root"


def parent(p):
    return posixpath.dirname(p.rstrip("/")) or "/"


def command_ok(cmd):
    """srvctl читает не больше 8192 байт — обрезанная команда опаснее отказа."""
    cmd = cmd.strip()
    if "\0" in cmd or len(cmd.encode("utf-8", "replace")) > 8000:
        raise BadInput("команда слишком длинная (до 8000 байт) — положи её в файл-скрипт")
    return cmd
