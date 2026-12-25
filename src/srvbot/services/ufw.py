"""Разбор вывода ufw и fail2ban."""
import re

from ..shell import srvctl

UFW_RULE = re.compile(r"^\[\s*(\d+)\]\s+(.*)$")


def ufw_rules():
    """→ (включён, [(номер, правило)], открыта ли веб-панель всем). Вместо «включён» None, если ufw не ответил."""
    rc, out = srvctl("ufwlist")
    rules = []
    for line in out.splitlines():
        m = UFW_RULE.match(line.strip())
        if m:
            rules.append((m.group(1), re.sub(r"\s{2,}", "  ", m.group(2)).strip()))
    active = "Status: active" in out if rc == 0 else None
    return active, rules, "PANEL_OPEN" in out.splitlines()


def f2b_parse():
    _, out = srvctl("f2b")
    jails = []
    for block in re.split(r"^== ", out, flags=re.M)[1:]:
        g = lambda rx: (re.search(rx, block) or [None, "?"])[1]  # noqa: E731
        ips = re.search(r"Banned IP list:\s*(.*)", block)
        jails.append((block.splitlines()[0].strip(), g(r"Currently banned:\s*(\d+)"), g(r"Total banned:\s*(\d+)"),
                      ips.group(1).split() if ips else []))
    return out, jails
