"""bans: fail2ban's bans on this host, read, added and lifted, for the cluster bot.

    cluster-bans list         every banned address, as JSON: [{"ip", "jail", "since"}]; one
                              the site declares (jail "blocklist") with the day it was first
                              banned as its since, and where and why as its "note"
    cluster-bans unban IP     IP's ban lifted in every jail, as JSON: {"ip", "unbanned"}
    cluster-bans ban IP...    each IP banned in the sshd jail, as that jail bans (for its
                              ban time, on its ports), as JSON: {"banned": [IP, ...]}; one
                              the jail ignores (the cluster's own) is left out
    cluster-bans serve        one of the above, from SSH_ORIGINAL_COMMAND (cluster-bot-serve)

Through fail2ban-client, the interface fail2ban documents: `status` names the jails,
`get JAIL banip --with-time` lists each jail's bans with when they began, and
`unban IP` lifts one in every jail and in fail2ban's database, so a restart does not
bring it back; `set sshd banip` bans whatever it is given, the ignored too, so ban()
looks first. The bot passes on the bans other hosts made and decides who may ask for an
unban (an administrator approves); this tool takes only well-formed addresses. Run as root.
Python 3.9 or newer, standard library only.
"""

import ipaddress
import json
import os
import re
import sys

from . import bot_serve, proc
from .cli import run_main
from .exits import CANNOT_RUN, OK, CannotRun, NoAnswer

TIMEOUT = 30
CLIENT = "fail2ban-client"
# The jail a ban passed on goes in: every host that bans has it (roles/fail2ban).
JAIL = "sshd"
# The jail of the bans the site declares (roles/fail2ban, fail2ban_blocklist_file): every
# host has them from its configuration.
BLOCKLIST = "blocklist"
# That jail's log, the declared list as the deploy writes it (roles/fail2ban vars
# fail2ban_blocklist): each line "YYYY-MM-DD ADDRESS NOTE". fail2ban keeps the address
# alone, and a time of its own for the day.
DECLARED = "/etc/fail2ban/deepops-blocklist"


class Error(CannotRun):
    """A request the tool refuses, said plainly."""


class Unanswered(NoAnswer, Error):
    """fail2ban did not answer: not running, failing, or past the timeout."""


def client(*words):
    """fail2ban-client's output; its failure (fail2ban not running, say) as Unanswered."""
    try:
        return proc.run([CLIENT, *words], timeout=TIMEOUT, capture_output=True, text=True).stdout
    except proc.CalledProcessError as e:
        raise Unanswered(
            f"{CLIENT} {words[0]}: {(e.stderr or e.stdout or '').strip() or e.returncode}"
        ) from None
    except proc.TimeoutExpired:
        raise Unanswered(f"{CLIENT} {words[0]}: no answer within {TIMEOUT}s") from None


def jails(status):
    """The jail names in `fail2ban-client status` ("`- Jail list:\tsshd, recidive")."""
    for line in status.splitlines():
        if "Jail list:" in line:
            return [j.strip() for j in line.split(":", 1)[1].split(",") if j.strip()]
    return []


def bans(jail, text):
    """A jail's bans from `get JAIL banip --with-time`: one line each,
    "IP \\tBEGIN + BANTIME = END" (BEGIN and END as YYYY-MM-DD HH:MM:SS, local time)."""
    out = []
    for line in text.splitlines():
        ip, _, rest = line.strip().partition(" ")
        if ip:
            out.append({"ip": ip, "jail": jail, "since": rest.split(" + ", 1)[0].strip()})
    return out


def address(text):
    """TEXT as an IP address (v4 or v6), or an Error. An IPv4 address written as IPv6
    (::ffff:192.0.2.1) is the IPv4 one, as fail2ban bans and ignores it: compared as
    written it was in no network of the ignored ones, the cluster's own."""
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        raise Error(f"not an IP address: {text!r}") from None
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def declared(path=DECLARED):
    """{address: (day, note)} of the site's declared list; {} where the host has none."""
    try:
        with open(path) as f:
            lines = [line.split(None, 2) for line in f if line.strip() and not line.startswith("#")]
    except FileNotFoundError:
        return {}
    return {address(ip): (day, " ".join(note).strip()) for day, ip, *note in lines}


def list_bans(run=client, path=DECLARED):
    out = [b for jail in jails(run("status")) for b in bans(jail, run("get", jail, "banip", "--with-time"))]
    of_site = [b for b in out if b["jail"] == BLOCKLIST]
    told = declared(path) if of_site else {}
    for b in of_site:
        if known := told.get(address(b["ip"])):
            b["since"], b["note"] = known
    return out


def unban(ip, run=client):
    ip = address(ip)
    return {"ip": ip, "unbanned": int(run("unban", ip).strip() or 0)}


def ban(ips, run=client):
    ignored = [ipaddress.ip_network(n, strict=False)
               for n in re.findall(r"[0-9a-fA-F:.]+(?:/\d+)?(?=\s|$)", run("get", JAIL, "ignoreip")) if _network(n)]  # fmt: skip
    ips = [ip for ip in map(address, ips) if not any(ipaddress.ip_address(ip) in n for n in ignored)]
    if ips:
        run("set", JAIL, "banip", *ips)
    return {"banned": ips}


def _network(text):
    try:
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        return None


# The most addresses one request bans.
MOST = 100
ARITY = {"list": (0,), "unban": (1,), "ban": range(1, MOST + 1)}


def served(original):
    """The argv a request over SSH (SSH_ORIGINAL_COMMAND) stands for, or an Error."""
    try:
        return ["cluster-bans", *bot_serve.request(original, ARITY)]
    except bot_serve.Error as e:
        raise Error(str(e)) from None


def main(argv=None):
    def body(args=(sys.argv if argv is None else argv)[1:]):
        if args == ["serve"]:
            args = served(os.environ.get("SSH_ORIGINAL_COMMAND"))[1:]
        if not args or len(args) - 1 not in ARITY.get(args[0], ()):
            print(__doc__.split("\n\n")[1], file=sys.stderr)
            return CANNOT_RUN
        op, *ips = args
        result = list_bans() if op == "list" else ban(ips) if op == "ban" else unban(*ips)
        print(json.dumps(result, sort_keys=True))
        return OK

    return run_main("cluster-bans", body)


if __name__ == "__main__":
    sys.exit(main())
