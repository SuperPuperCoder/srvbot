"""Файловый менеджер (всё, кроме подсчёта размеров, — после PIN)."""
import logging
import os

from ..auth import confirm_kb, sess
from ..router import action, ask_input, on_input, ref, route
from ..shell import run_raw, srvctl
from ..text import esc, fits, human, lost_symbols, pre, tg_len, to_int
from ..tg import BACK, bg, kb, rk, send, send_file, show
from ..validators import BadInput, integer, optional, parent, path_ok
from .terminal import LONG

log = logging.getLogger("srvbot")

PATH = ref(("📁 Файлы", "files"))
FM_PAGE = 12
FM_QUICK = ["/root", "/etc", "/var/log", "/opt", "/"]


def fm_dir(msg, uid, path, page=0):
    rc, out = srvctl("ls", path)
    if rc != 0:
        show(msg, f"❌ {esc(out)}", kb([[("🏠 /root", f"fd:{rk('/root')}"), BACK]]))
        return
    sess(uid)["fm"] = path
    items = []
    for line in out.splitlines():
        f = line.split("\t", 5)
        if len(f) == 6:
            items.append(f)
    items.sort(key=lambda f: (f[0] != "d", f[5].lower()))
    pages = max(1, (len(items) + FM_PAGE - 1) // FM_PAGE)
    page = max(0, min(page, pages - 1))
    rows = []
    for t, size, mt, mode, user, name in items[page * FM_PAGE:(page + 1) * FM_PAGE]:
        full = (path.rstrip("/") + "/" + name)
        if t == "d":
            rows.append([(f"📁 {name[:40]}", f"fd:{rk(full)}")])
        elif t == "l":
            rows.append([(f"🔗 {name[:40]}", f"ff:{rk(full)}")])
        else:
            rows.append([(f"📄 {name[:32]} · {human(to_int(size))}", f"ff:{rk(full)}")])
    k = rk(path)
    nav = []
    if page > 0:
        nav.append(("◀️", f"fd:{k}:{page - 1}"))
    if pages > 1:
        nav.append((f"{page + 1}/{pages}", f"fd:{k}:{page}"))
    if page < pages - 1:
        nav.append(("▶️", f"fd:{k}:{page + 1}"))
    rows.append(nav)
    rows.append([("⬆️ Вверх", f"fd:{rk(parent(path))}"), ("⬆️📤 Загрузить сюда", f"fu:{k}")])
    rows.append([("📊 Размеры", f"fs:{k}"), ("✍️ Перейти", "fgo"), ("🔄", f"fd:{k}:{page}")])
    rows.append([(q, f"fd:{rk(q)}") for q in FM_QUICK if q != path][:4])
    rows.append([BACK])
    nd = sum(1 for i in items if i[0] == "d")
    show(msg, f"📁 <code>{esc(path)}</code>\nПапок: {nd} · файлов: {len(items) - nd}"
              + ("" if items else "\n(пусто)"), kb(rows))


def fm_file(msg, path):
    rc, out = srvctl("stat", path)
    f = out.split("\t")
    if rc != 0 or len(f) < 5:
        show(msg, f"❌ {esc(out)}", kb([[("⬅️ Папка", f"fd:{rk(parent(path))}")]]))
        return
    k = rk(path)
    if f[5:] == ["dir"]:
        show(msg, f"🔗 <code>{esc(path)}</code>\n\nЭто ссылка на папку." if "link" in f[0] else f"📁 <code>{esc(path)}</code>",
             kb([[("📂 Открыть", f"fd:{k}"), ("🗑 Удалить", f"fr:{k}")], [("⬅️ Папка", f"fd:{rk(parent(path))}"), BACK]]))
        return
    show(msg, f"📄 <code>{esc(path)}</code>\n\nТип: {esc(f[0])}\nРазмер: {human(to_int(f[1]))}\n"
              f"Изменён: {esc(f[2][:19])}\nПрава: {esc(f[3])} · {esc(f[4])}",
         kb([[("👁 Показать", f"fv:{k}"), ("⬇️ Скачать", f"fg:{k}")],
             [("✏️ Заменить", f"fe:{k}"), ("🗑 Удалить", f"fr:{k}")],
             [("⬅️ Папка", f"fd:{rk(parent(path))}"), BACK]]))


def fm_view(cid, path):
    rc, out = srvctl("head", path)
    part = " (первые 64 КБ, целиком — «⬇️ Скачать»)" if rc == 4 else ""
    if rc not in (0, 4):
        send(cid, "❌ " + esc(out))
    elif out == "__BINARY__":
        send(cid, "Это бинарный файл — показать нельзя, можно скачать ⬇️.")
    elif not out:
        send(cid, "Файл пустой.")
    elif part or not fits(out):
        send_file(cid, out, os.path.basename(path) + ".txt", "👁 " + path[-900:] + part)
    else:
        send(cid, f"👁 <code>{esc(path)}</code>\n" + pre(out))


def fm_get(cid, path):
    rc, data, err = run_raw(["get", path], 180)
    if rc != 0:
        send(cid, "❌ " + esc(err or "не удалось прочитать"))
        return
    if not data:   # пустой документ Telegram не принимает
        send(cid, f"Файл <code>{esc(path)}</code> пустой, скачивать нечего.")
        return
    send_file(cid, data, os.path.basename(path) or "file", "⬇️ " + path[-900:])


def fm_du(msg, path):
    show(msg, f"⏳ Считаю размеры в <code>{esc(path)}</code>… (до минуты)")
    rc, out = srvctl("du", path, timeout=120)
    rows, lines = [], []
    total = 0
    for line in out.splitlines():
        size, _, p = line.partition("\t")
        if not size.isdigit():
            continue
        if p.rstrip("/") == path.rstrip("/") or p == path:
            total = int(size)
            continue
        lines.append((int(size), p))
    for size, p in lines[:12]:
        pct = size / total * 100 if total else 0
        rows.append([(f"{human(size)} · {pct:.0f}% · {os.path.basename(p)[:28]}", f"fs:{rk(p)}")])
    rows.append([("📁 Открыть папку", f"fd:{rk(path)}"), ("⬆️", f"fs:{rk(parent(path))}"), BACK])
    show(msg, f"📊 <b>Что занимает место</b>\n<code>{esc(path)}</code> — всего {human(total)}\n"
              "Нажми на папку, чтобы заглянуть глубже.", kb(rows))


@route("files", pin=True)
def files(ctx):
    fm_dir(ctx.msg, ctx.uid, sess(ctx.uid).get("fm") or "/root")


@route("fd", PATH, optional(integer(), 0), pin=True)
def folder(ctx, path, page):
    fm_dir(ctx.msg, ctx.uid, path, page)


@route("ff", PATH, pin=True)
def file_info(ctx, path):
    fm_file(ctx.msg, path)


@route("fv", PATH, pin=True)
def file_view(ctx, path):
    fm_view(ctx.cid, path)


@route("fg", PATH, pin=True)
def file_get(ctx, path):
    bg(fm_get, ctx.cid, path)


@route("fs", PATH)
def folder_sizes(ctx, path):
    bg(fm_du, ctx.msg, path)


@route("fe", PATH, pin=True)
def file_edit(ctx, path):
    ask_input(ctx, "edit", f"✏️ Пришли новое содержимое для <code>{esc(path)}</code> — текстом "
                           "(целиком) или файлом-документом.", path, "files")


@route("fr", PATH, pin=True)
def file_remove(ctx, path):
    ctx.show(f"🗑 Удалить <code>{esc(path)}</code>?\nВосстановить будет нельзя. Если это ссылка, удалится только она.",
             confirm_kb(("frm", path), f"ff:{rk(path)}"))


@route("fu", PATH, pin=True)
def file_upload(ctx, path):
    ask_input(ctx, "upload", f"📤 Пришли файл (как документ, до 20 МБ) — сохраню в <code>{esc(path)}</code>.",
              path, "files")


@route("fgo", pin=True)
def go_to(ctx):
    ask_input(ctx, "fgo", "✍️ Напиши путь к папке, например <code>/etc/nginx</code>", None, "files")


@on_input("fgo", pin=True)
def go_to_input(m, text, _):
    path = path_ok(text)
    fm_dir(send(m.chat.id, "📁"), m.from_user.id, path)


@on_input("edit", pin=True)
def edit_input(m, _, path):
    text = m.text or ""   # без strip: отступы и пустые строки в файле важны
    if tg_len(text) >= LONG:   # остаток придёт отдельным сообщением: ждать его нельзя, он затёр бы файл
        send(m.chat.id, "❌ Слишком длинно: Telegram делит такой текст на части, и файл получился бы обрезанным. "
                        "Пришли его документом.", kb([[("✏️ Заменить", f"fe:{rk(path)}"), BACK]]))
        return
    if lost_symbols(m):
        raise BadInput("Telegram превратил часть текста в оформление и убрал символы. Пришли содержимое документом")
    data = (text if text.endswith("\n") else text + "\n").encode("utf-8", "replace")
    send(m.chat.id, f"Заменить содержимое <code>{esc(path)}</code> на присланный текст ({len(data)} байт)?\n"
                    "Старая версия сохранится рядом как <code>.bak-дата</code>.",
         confirm_kb(("fput", path, data), f"ff:{rk(path)}"))


@on_input("upload", pin=True, file=True)
def upload_input(m, _, folder_path):
    """Сам файл принимает receive_file (см. messages.py) — здесь только тип ожидания."""


def receive_file(cid, path, data):
    send(cid, f"Сохранить файл ({human(len(data))}) как <code>{esc(path)}</code>?\n"
              "Если такой файл есть — старый сохраню рядом как <code>.bak-дата</code>.",
         confirm_kb(("fput", path, data), f"fd:{rk(parent(path))}"))


@action("fput", pin=True, slow=True)
def file_put(ctx, path, data):
    ctx.show("⏳ Сохраняю…")
    rc, out, err = run_raw(["put", path, str(len(data))], 120, data)
    log.info("файл записан %s rc=%s", path, rc)
    ctx.show(f"{'✅' if rc == 0 else '❌'} {esc((out.decode('utf-8', 'replace') + err).strip())}",
             [[("📄 К файлу", f"ff:{rk(path)}"), ("📁 Папка", f"fd:{rk(parent(path))}")]])


@action("frm", pin=True)
def file_rm(ctx, path):
    rc, out = srvctl("rm", path)
    ctx.show(f"{'✅' if rc == 0 else '❌'} {esc(out)}", [[("📁 Папка", f"fd:{rk(parent(path))}"), BACK]])
