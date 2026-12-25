import pytest

from srvbot import validators as v


@pytest.mark.parametrize("text, want", [
    ("8443", ("any", "8443", "any")),
    ("8443/UDP", ("udp", "8443", "any")),
    ("1000:2000", ("tcp", "1000:2000", "any")),
    ("22 10.0.0.5/8", ("any", "22", "10.0.0.0/8")),
    ("443/tcp 2001:db8::1", ("tcp", "443", "2001:db8::1/128")),
])
def test_rule(text, want):
    assert v.parse_rule_input(text) == want


@pytest.mark.parametrize("text", ["", "0", "65536", "80/", "80/icmp", "1:2:3", "2000:1000", "80 нет", "80 1.1.1.1 x",
                                  "-1", "٨٠", "80;reboot"])
def test_rule_rejects(text):
    with pytest.raises(v.BadInput):
        v.parse_rule_input(text)


@pytest.mark.parametrize("host", ["-oProxyCommand=x", "a b", "a;b", "", "x" * 254, "a\n"])
def test_host_rejects(host):
    with pytest.raises(v.BadInput):
        v.host_ok(host)


def test_host_port():
    assert v.host_port("example.com 443") == ("example.com", 443)
    assert v.host_port("example.com", 443) == ("example.com", 443)
    assert v.host_port("example.com:8443", 443) == v.host_port("https://example.com:8443/x?y#z", 443) == ("example.com", 8443)
    assert v.host_port("https://user@example.com/a") == ("example.com", 443) and v.host_port("http://example.com") == ("example.com", 80)
    assert v.host_port("https://[2001:db8::1]:8443/") == ("2001:db8::1", 8443) and v.host_ok("2001:db8::1") == "2001:db8::1"
    assert v.host_ok("https://пример.рф/путь") == "xn--e1afmkfd.xn--p1ai" and v.host_ok("example.com/") == "example.com"
    for bad in ("example.com", "a 99999", "a b c", "", "a:99999", "https://", "https://a:x/", "https://-o/", "https://a:0/"):
        with pytest.raises(v.BadInput):
            v.host_port(bad)


def test_paths():
    assert v.path_ok(" /etc/../var//log/ ") == "/var/log"
    assert v.path_ok("etc") == "/etc"
    assert v.path_ok("/../../..") == "/"
    assert v.parent("/a/b/") == "/a" and v.parent("/") == "/"
    for bad in ("/a\nb", "/a\0b", "/" + "x" * 1100):
        with pytest.raises(v.BadInput):
            v.path_ok(bad)


def test_command_is_never_truncated():
    assert v.command_ok(" ls ") == "ls"
    with pytest.raises(v.BadInput):
        v.command_ok("я" * 4096)   # 8192 байта: srvctl обрезал бы
