import pytest

from srvbot import router
from srvbot.router import resolve
from srvbot.tg import bot, kb, rk
from srvbot.validators import BadInput, integer, optional


def test_longest_key_wins_and_tail_keeps_colons():
    assert resolve("sch:t:04:30")[1] == ["04:30"]
    assert resolve("sch:r:off")[0].fn.__name__ == "report_off"
    assert resolve("ask:svca:stop:" + rk("nginx"))[1] == ["stop", "nginx"]
    assert resolve("fd:" + rk("/etc"))[1] == ["/etc", 0]


@pytest.mark.parametrize("data", ["", ":", "нет", "menu:x", "mon", "mon:7", "svl:run", "svl:run:-1", "svl:run:x", "p:abc",
                                  "p:0", "p:99999999999", "sch:t:25:00", "sch:n:hack", "su:zzz", "ask:kill:5:HUP",
                                  "ask:svc:enable:0", "cl:all", "dpb:nobot", "tl:rm", "fwd:0", "a" * 500])
def test_bad_buttons_are_rejected_politely(user, data):
    with pytest.raises(BadInput):
        resolve(data)
    assert user.press(data).startswith("⌛")


def test_duplicate_route_is_an_error():
    with pytest.raises(RuntimeError):
        router.route("menu")(lambda ctx: None)


def test_optional_arguments_are_last():
    for key, r in router.ROUTES.items():
        flags = [hasattr(s, "default") for s in r.specs]
        assert flags == sorted(flags), key
    assert optional(integer(), 3).default == 3


def test_handler_crash_does_not_escape(user, monkeypatch):
    def boom(ctx):
        raise RuntimeError("сбой <x> " + bot.token)
    monkeypatch.setitem(router.ROUTES, "boom", router.Route(boom, (), False, ""))
    text = user.press("boom")
    assert "сбой &lt;x&gt;" in text and bot.token not in text
    assert "Выбери раздел" in user.press("menu")


def test_too_long_button_is_skipped():
    m = kb([[("ok", "menu"), ("плохая", "x" * 65)], [("плохая", "x" * 65)]])
    assert [[b.text for b in row] for row in m.keyboard] == [["ok"]]
