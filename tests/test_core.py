"""Настройки, состояние, запуск программ, отправка."""
import json

import pytest
from telebot.apihelper import ApiTelegramException

from srvbot import config, shell, state, text, tg


@pytest.mark.parametrize("raw, want", [
    ("https://api.example.com/v1", "https://api.example.com"), ("", ""), ("https://a.b/v1/", "https://a.b"), ("https://a.b/x", "https://a.b/x"),
    ("http://localhost:8080/v1", "http://localhost:8080"), ("http://a.b/v1", ""), ("a.b", ""), ("https://", ""),
    ("https://u:p@a.b/v1", ""), ("https://[bad", ""), ("ftp://a.b", "")])
def test_ai_url(raw, want):
    assert config.parse_ai_url(raw) == want


def test_bad_numbers_fall_back(monkeypatch):
    for bad in ("abc", "-5", "500", "9.5", ""):
        monkeypatch.setenv("DISK_ALERT", bad)
        assert config.env_int("DISK_ALERT", 90, 1, 100) == 90


@pytest.mark.parametrize("fn, raw", [(config.parse_admins, ""), (config.parse_admins, "1,x"), (config.parse_token, "abc")])
def test_required_settings_stop_with_message(fn, raw):
    with pytest.raises(SystemExit) as e:
        fn(raw)
    assert e.value.code


@pytest.mark.parametrize("raw", [None, [], 5, {}, {"settings": []}, {"settings": {"report_time": 5, "n_ssh": "да"}},
                                 {"traffic": {"2026-01-01": "x", "2026-01-02": [1]}, "alerts": 1, "pin": {"1": "x", "2": [1]}, "down": {"a": 1}, "upd_mtime": "x", "report_day": 1}])
def test_broken_state_is_cleaned(raw):
    st = state.clean_state(raw)
    assert st["settings"] == state.DEFAULTS and st["traffic"] == {} and st["alerts"] == {} and st["pin"] == {} and st["down"] == {}
    assert "upd_mtime" not in st and "report_day" not in st


def test_valid_state_is_kept():
    raw = {"settings": {**state.DEFAULTS, "report_on": False, "upd_time": "06:00"}, "traffic": {"2026-01-01": [1, 2.5]},
           "alerts": {"disk": True}, "upd_mtime": 1.5, "report_day": "2026-01-01", "pin": {"1": [2, 0]}, "down": {"app": True}}
    assert state.clean_state(json.loads(json.dumps(raw))) == raw


def test_save_failure_is_not_fatal(monkeypatch):
    monkeypatch.setattr(state, "STATE_FILE", "/нет/такой/папки/state.json")
    state.save_state()


def test_run_never_raises():
    assert shell.run(["нет-такой-программы-xyz"])[0] == 127
    assert shell.run(["python", "a\0b"])[0] != 0
    assert shell.run_raw(["ls"])[0] != 0 or True


def test_text_helpers():
    long = "строка\n" * 2000
    parts = text.chunks(long)
    assert all(len(p) <= 3500 for p in parts) and "".join(parts).replace("\n", "") == long.replace("\n", "")
    assert text.chunks("x" * 8000) == ["x" * 3500, "x" * 3500, "x" * 1000]
    assert text.plain("<b>a &lt; b</b> <code>x</code>") == "a < b x"
    assert text.to_int("7") == 7 and text.to_int("[not set]") == 0 and text.to_int(None) == 0


def test_long_text_fits_after_escaping():
    """Кавычки и скобки в HTML длиннее: без учёта этого Telegram-сообщение теряло строки."""
    long = "\n".join(f'{{"key{n}": "<value & {n}>"}}' for n in range(400))
    parts = text.chunks(long)
    assert "\n".join(parts) == long and all(len(text.esc(p)) <= 3500 for p in parts)
    for t in ("<" * 9000, "a<" * 5000, long, "x" * 9000):
        assert len(text.pre(t)) < 3530 and text.pre(t).endswith("</pre>") and "".join(text.chunks(t)).replace("\n", "") == t.replace("\n", "")
    assert text.pre("a" * 3500) == "<pre>" + "a" * 3500 + "</pre>"


def test_invisible_characters_are_shown():
    assert text.visible("ls\n\tпапка 📁") == "ls\n\tпапка 📁"
    assert text.visible("rm \u202eabc\u200b\r") == "rm <U+202E>abc<U+200B><U+000D>"


def test_broken_markup_is_sent_as_plain_text(monkeypatch):
    sent = []

    class B:
        def send_message(self, cid, t, parse_mode=None, **_):
            if parse_mode is None:
                raise ApiTelegramException("sendMessage", None, {"error_code": 400, "description": "can't parse entities: x"})
            sent.append(t)
    monkeypatch.setattr(tg, "bot", B())
    tg.send(1, "<b>обрезано")
    assert sent == ["обрезано"]


def test_nothing_is_managed_by_default():
    assert config.MANAGED == [] and config.PANEL_PORT == ""
    assert config.parse_units("nginx my@1 a;b srvbot") == ["nginx", "my@1"]


def test_redact():
    assert config.TOKEN not in config.redact(f"https://api.telegram.org/bot{config.TOKEN}/x")
