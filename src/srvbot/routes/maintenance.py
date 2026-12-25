"""Очистка диска."""
import psutil

from ..auth import confirm_kb
from ..router import action, route
from ..services.caches import reboot_needed
from ..shell import srvctl
from ..text import esc, human
from ..tg import BACK, kb, rk, show
from ..validators import choice

CLEAN = {
    "apt": ("🗑 Кэш apt", "скачанные пакеты .deb — безопасно"),
    "journal": ("📜 Журналы", "оставить системный журнал за 14 дней / 100 МБ"),
    "logs": ("🗂 Старые логи", "архивы логов *.gz, *.1 в /var/log"),
    "tmp": ("🧽 Временные", "файлы в /tmp и /var/tmp старше 7 дней"),
    "autoremove": ("📦 Ненужные пакеты", "apt autoremove: старые ядра и забытые зависимости"),
    "docker": ("🐳 Мусор Docker", "остановленные контейнеры, неиспользуемые сети и образы без тегов"),
}


def maint_screen(msg):
    show(msg, "⏳ Считаю…")
    _, out = srvctl("cleaninfo", timeout=90)
    info = dict(line.split("|", 1) for line in out.splitlines() if "|" in line)
    du = psutil.disk_usage("/")

    def sz(key):
        v = info.get(key, "")
        return human(int(v)) if v.isdigit() else "—"
    lines = [f"💾 Диск: {human(du.used)} из {human(du.total)} ({du.percent:.0f}%) · свободно {human(du.free)}", "",
             f"🗑 Кэш apt: {sz('apt')}", f"📜 Журнал systemd: {sz('journal')}", f"🗂 Старые логи: {sz('logs')}",
             f"🧽 Временные (&gt;7 дн): {sz('tmp')}",
             f"📦 Ненужных пакетов: {esc(info.get('autoremove', '?'))} · установлено ядер: {esc(info.get('kernels', '?'))}"]
    if "docker" in info:
        lines.append(f"🐳 Docker можно освободить: {esc(info['docker'].replace(';', ', ') or '—')}")
    if reboot_needed():
        lines.append("\n🔁 Ждёт перезагрузки — после неё старые ядра можно будет удалить через «Ненужные пакеты».")
    keys = [k for k in CLEAN if k != "docker" or "docker" in info]
    rows = [[(CLEAN[k][0], f"cl:{k}") for k in keys[i:i + 2]] for i in range(0, len(keys), 2)]
    rows += [[("📊 Что занимает место", f"fs:{rk('/')}")], [("🔄", "maint"), BACK]]
    show(msg, "🧹 <b>Очистка и обслуживание</b>\n\n" + "\n".join(lines), kb(rows))


@route("maint")
def maintenance(ctx):
    maint_screen(ctx.msg)


@route("cl", choice(*CLEAN))
def ask_clean(ctx, what):
    title, why = CLEAN[what]
    ctx.show(f"{title}\n{why}.\n\nЗапустить очистку?", confirm_kb(("clean", what), "maint"))


@action("clean")
def do_clean(ctx, what):
    ctx.show(f"⏳ {CLEAN[what][0]}: чищу…")
    before = psutil.disk_usage("/").free
    rc, out = srvctl("clean", what, timeout=900)
    freed = psutil.disk_usage("/").free - before
    ctx.show(f"{'✅' if rc == 0 else '❌'} {CLEAN[what][0]}\n{esc(out[-800:])}\n\nОсвободилось: {human(max(0, freed))}",
             [[("🧹 Обслуживание", "maint"), BACK]])
