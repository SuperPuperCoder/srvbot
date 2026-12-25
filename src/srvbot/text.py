"""Форматирование текста: чистые функции без побочных эффектов."""
import html
import re
import time
import unicodedata

esc = html.escape
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def fits(text, limit=3500):
    """Влезет ли текст в сообщение: считаем после esc(), иначе лишнее отрезалось бы вместе с тегами."""
    return len(esc(text)) <= limit


def pre(text, limit=3500):
    if not fits(text, limit):
        text = text[-limit:]
        while not fits(text, limit):   # знак «<» занимает четыре места
            text = text[(len(esc(text)) - limit + 5) // 6:]
        text = "…\n" + text
    return f"<pre>{esc(text)}</pre>"


def cut(text, limit=4000):
    return text if len(text) <= limit else text[:limit] + "\n…"


def visible(text):
    """Невидимые символы → их коды: с ними команда на экране может отличаться от настоящей."""
    return "".join(f"<U+{ord(c):04X}>" if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") else c
                   for c in text)


def tg_len(text):
    """Длина, как её считает Telegram: в единицах UTF-16, эмодзи занимает две."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def lost_symbols(m):
    """Telegram превращает `x`, **x**, __x__ и ||x|| в оформление, а сами символы убирает: команда стала бы другой.
    Текст, целиком оформленный как код (так копируют команды), не искажён."""
    size = tg_len(m.text or "")
    return any(e.type in ("bold", "italic", "strikethrough", "spoiler", "code", "pre", "text_link")
               and not (e.type in ("code", "pre") and e.offset == 0 and e.length >= size)
               for e in getattr(m, "entities", None) or [])


def human(b, unit="Б"):
    for u in ("", "К", "М", "Г", "Т"):
        if abs(b) < 1024 or u == "Т":
            return f"{b:.0f} {u}{unit}" if u == "" else f"{b:.1f} {u}{unit}"
        b /= 1024
    return str(b)


def rate(bps):
    bits = bps * 8
    if bits < 1000:
        return f"{bits:.0f} бит/с"
    if bits < 1e6:
        return f"{bits / 1e3:.1f} Кбит/с"
    if bits < 1e9:
        return f"{bits / 1e6:.1f} Мбит/с"
    return f"{bits / 1e9:.2f} Гбит/с"


def pbar(p, w=10):
    f = max(0, min(w, round(p / 100 * w)))
    return "█" * f + "░" * (w - f)


BARS = "▁▂▃▄▅▆▇█"


def spark(vals, width=24, top=None):
    if not vals:
        return "нет данных"
    n = len(vals)
    step = max(1.0, n / width)
    out, i = [], 0.0
    while int(i) < n and len(out) < width:
        chunk = vals[int(i):max(int(i + step), int(i) + 1)]
        out.append(sum(chunk) / len(chunk))
        i += step
    hi = top or max(out) or 1
    return "".join(BARS[min(7, int(v / hi * 7.999))] for v in out)


def fmt_td(s):
    d, s = divmod(int(s), 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    return f"{d} д {h} ч {m} мин" if d else f"{h} ч {m} мин"


def ago(ts):
    s = int(time.time() - ts)
    return "только что" if s < 60 else f"{s // 60} мин назад" if s < 3600 else f"{s // 3600} ч назад"


def to_int(v, default=0):
    """Число из вывода внешней программы: мусор → default, а не исключение."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def plain(text):
    """HTML-сообщение → обычный текст (запасной вариант, если Telegram не принял разметку)."""
    return html.unescape(re.sub(r"</?[a-z]+(\s[^<>]*)?>", "", text))


def chunks(text, size=3500):
    """Режет длинный текст на части для Telegram, по возможности по переводам строк. size — длина после esc()."""
    out = []
    while not fits(text, size):
        top = size
        while not fits(text[:top], size):
            top -= (len(esc(text[:top])) - size + 5) // 6
        i = text.rfind("\n", top // 2, top)
        i = top if i < 0 else i
        out.append(text[:i])
        text = text[i:].lstrip("\n")
    if text:
        out.append(text)
    return out
