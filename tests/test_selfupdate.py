"""Обновление самого бота: проверка GitHub, /update и сообщение после перезапуска."""
import time

import pytest
import requests

from conftest import PIN
from srvbot import VERSION
from srvbot.routes import selfupdate
from srvbot.services import release

REAL_LATEST = release.latest


@pytest.fixture
def github(monkeypatch, calls):
    """github("9.9") — какой релиз сейчас последний; state и отправленные уведомления."""
    def set_version(v):
        def latest():
            if isinstance(v, Exception):
                raise v
            return v
        monkeypatch.setattr(release, "latest", latest)
        monkeypatch.setattr(release, "_next", 0)
    set_version.state, set_version.sent = {}, []
    for mod in (release, selfupdate):
        monkeypatch.setattr(mod, "STATE", set_version.state)
        monkeypatch.setattr(mod, "save_state", lambda: None)
    monkeypatch.setattr(release, "SET", {"n_ver": True})
    monkeypatch.setattr(release, "notify", lambda text, *_: set_version.sent.append(text))
    monkeypatch.setattr(selfupdate.time, "sleep", lambda _: None)
    return set_version


def test_versions_are_compared_as_numbers():
    assert release.newer("4.10", "4.9") and release.newer("4.5.1", "4.5") and release.newer("5.0", "4.99.9")
    assert not release.newer("4.5", "4.5") and not release.newer("4.5.0", "4.5") and not release.newer("4.4.9", "4.5")


@pytest.mark.parametrize("tag, ok", [("v4.6", True), ("4.6.1", True), ("v4.6-beta", False), ("v4.6;id", False), ("", False), (None, False)])
def test_release_answer_is_checked(monkeypatch, tag, ok):
    class Reply:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"tag_name": tag})
    monkeypatch.setattr(requests, "get", lambda *a, **k: Reply)
    if ok:
        assert REAL_LATEST() == tag.removeprefix("v")
    else:
        with pytest.raises(ValueError):
            REAL_LATEST()


def test_new_version_is_announced_once(github, monkeypatch):
    github(VERSION)
    release.tick()
    github("99.1")
    release.tick()
    release.tick()             # срок ещё не подошёл
    monkeypatch.setattr(release, "_next", 0)
    release.tick()             # подошёл, но об этой версии уже сказано
    assert len(github.sent) == 1 and "99.1" in github.sent[0] and "/update" in github.sent[0]
    github("99.2")
    monkeypatch.setitem(release.SET, "n_ver", False)
    release.tick()
    assert len(github.sent) == 1
    monkeypatch.setitem(release.SET, "n_ver", True)
    github(requests.ConnectionError("нет сети"))
    release.tick()
    assert len(github.sent) == 1 and release._next < time.time() + release.EVERY


def test_update_command(user, calls, github):
    github(VERSION)
    assert "последняя версия" in user.say("/update")
    github(requests.ConnectionError())
    assert "не ответил" in user.say("/update")
    github("99.1")
    assert "99.1" in user.say("/update") and "root" in user.bot.last
    assert "PIN" in user.click("Обновить")
    assert not [c for c in calls if c[0] == "selfupdate"]
    calls.reply["selfupdate"] = (1, "контрольная сумма bot.zip не совпала")
    assert "не совпала" in user.say(PIN) and "selfupdate" not in github.state
    assert ("selfupdate", "99.1") in calls and github.state["release_told"] == "99.1"
    calls.reply["selfupdate"], calls.reply["selfupdlog"] = (0, "запущено"), (0, "✖ нет места")
    text = user.press("self:go:99.1")   # установщик закончился, а бот так и не перезапущен
    assert "не поставилось" in text and "нет места" in text and "selfupdate" not in github.state
    n = len(calls)
    user.press("self:go:1;id")
    assert not [c for c in calls[n:] if c[0] == "selfupdate"]


def test_failed_version_is_not_offered_again(user, github):
    github("99.1")
    github.state["selfupdate"] = ["99.1", time.time() - 60]
    assert "не заработала" in selfupdate.started_note()
    release.tick()
    assert not github.sent and "уже ставили" in user.say("/update")
    github("99.2")
    release.tick()
    assert len(github.sent) == 1 and "уже ставили" not in user.say("/update")


def test_result_after_restart(github, monkeypatch):
    assert selfupdate.started_note() == ""
    github.state["selfupdate"] = [VERSION, time.time() - 60]
    said = []
    monkeypatch.setattr(selfupdate, "notify", said.append)
    note = selfupdate.started_note()
    assert "Проверяю" in note and "✅" not in note and "selfupdate" in github.state   # упадёт — прежняя версия скажет об откате
    selfupdate.confirmed()
    selfupdate.confirmed()
    assert len(said) == 1 and "поставлено" in said[0] and selfupdate.started_note() == ""
    github.state["selfupdate"] = ["99.1", time.time() - 60]
    selfupdate.confirmed()
    assert len(said) == 1 and "99.1 не заработала" in selfupdate.started_note() and selfupdate.started_note() == ""
    for old in (["99.1", time.time() - 10 ** 6], "мусор", [1, 2]):
        github.state["selfupdate"] = old
        assert selfupdate.started_note() == ""
