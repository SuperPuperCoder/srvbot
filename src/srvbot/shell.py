"""Запуск программ. Функции не бросают исключений: ошибка запуска — это код возврата и текст."""
import subprocess

from .config import SRVCTL


def _failure(e, cmd):
    if isinstance(e, subprocess.TimeoutExpired):
        return 124, "превышено время ожидания"
    if isinstance(e, FileNotFoundError):
        return 127, f"не найдена программа {cmd[0]}"
    return 126, f"не удалось запустить {cmd[0]}: {e}"


def run(cmd, timeout=60, inp=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, input=inp)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:   # ValueError — нулевой байт в аргументе
        return _failure(e, cmd)


def srvctl(*args, timeout=120, inp=None):
    return run(SRVCTL + list(args), timeout, inp)


def run_raw(args, timeout=120, inp=None):
    """srvctl с бинарным вводом/выводом (для файлов и архивов)."""
    cmd = SRVCTL + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, input=inp)
        return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace").strip()
    except (subprocess.TimeoutExpired, OSError, ValueError) as e:
        rc, err = _failure(e, cmd)
        return rc, b"", err
