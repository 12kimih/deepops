"""bans over a fail2ban-client that prints what each case says: the bans read, added and lifted,
what the bot's key may ask for, and addresses of every shape."""

import random

from judge import Case, unreadable

STATUS = "Status\n|- Number of jail:\t2\n`- Jail list:\tsshd, recidive\n"
SSHD = "192.0.2.7 \t2026-11-20 03:12:44 + -1 = 9999-12-31 23:59:59\n2001:db8::5 \t2026-11-21 10:00:00 + 600 = 2026-11-21 10:10:00\n"
BLOCKED = "192.0.2.9 \t2026-12-26 03:00:00 + -1 = 9999-12-31 23:59:59\n2001:db8::5 \t2026-12-26 03:00:00 + -1 = x\n198.51.100.7 \t2026-12-26 03:00:00 + -1 = x\n192.0.2.10 \t2026-12-26 03:00:00 + -1 = x\n"
IGNORED = "These IP addresses/networks are ignored:\n|- 127.0.0.0/8\n|- ::1\n|- 2001:db8:1::/48\n`- 198.51.100.0/24\n"
CLIENT = """case "$*" in
status) cat status ;; "get sshd ignoreip") cat ignored ;; get*) cat "bans.$2" 2>/dev/null ;;
set*) echo "$(($# - 3))" ;; unban*) cat unbanned ;; esac
"""


def cases():
    out = []

    def add(
        name,
        *args,
        status=STATUS,
        sshd=SSHD,
        recidive="",
        ignored=IGNORED,
        unbanned="1\n",
        client=CLIENT,
        asked=None,
        site=None,
        **kw,
    ):
        if site is not None:
            kw = {"paths": {"/etc/fail2ban/deepops-blocklist": "declared"}, **kw}
        files = {
            "status": status,
            "bans.sshd": sshd,
            "bans.recidive": recidive,
            "bans.blocklist": BLOCKED,
            **({} if site is None else {"declared": site}),
            "ignored": ignored,
            "unbanned": unbanned,
            "replies/fail2ban-client": client,
        }
        env = {"SSH_ORIGINAL_COMMAND": asked}
        out.append(Case(name, "bans", args, files=files, **{"fakes": "operations", "env": env, **kw}))

    add("list", "list")
    add("list, two jails with bans", "list", recidive="192.0.2.7 \t2026-11-20 03:12:44 + 5 = x\n")
    declares = "Status\n`- Jail list:\tblocklist, sshd\n"
    lists = {
        "whole": "# the site's\n\n2024-03-01 192.0.2.9 gate: scans of every port\n2025-01-02 2001:DB8::5 login1  tries  names \n2025-01-02\t::ffff:198.51.100.7\t한글 까닭\n",
        "without a note": "2024-03-01 192.0.2.9\n2024-03-02   192.0.2.10   \n",
        "twice": "2024-03-01 192.0.2.9 first\n2024-03-02 192.0.2.9 second\n",
        "of others": "2024-03-01 203.0.113.1 x\n",
        "empty": "",
        "of comments": "#\n #2024 192.0.2.9 x\n",
        "with ends of Windows": "2024-03-01 192.0.2.9 gate\r\n",
        "of no address": "2024-03-01 host.example x\n",
    }  # fmt: skip
    for name, site in lists.items():
        add(f"list, declared {name}", "list", status=declares, site=site)
    # One that would fail the run, were it read for a host without that jail.
    unused = lambda top: [f"?path\t/etc/fail2ban/deepops-blocklist\t{top}/declared"]  # noqa: E731
    add("list, declared wrongly, no such jail", "list", site=lists["of no address"], paths={}, host=unused)
    add("list, declared of one word", "list", status=declares, site="2024-03-01\n", uncaught="cluster-bans")
    add("list, declared of no text", "list", status=declares, site=b"2024 192.0.2.9 \xff\n", uncaught="cluster-bans")  # fmt: skip
    add("list, declared unread", "list", status=declares, site=unreadable)
    add("list, nothing declared", "list", status=declares)
    add("list, no jails", "list", status="Status\n`- Jail list:\t\n")
    add("list, no line of jails", "list", status="Status\n")
    add("list, odd jails", "list", status="x Jail list: sshd,, a:b ,한글\nJail list: other\n")
    add(
        "list, bans of another shape",
        "list",
        sshd="\n  \n1.2.3.4\n1.2.3.4\t2026 + 5\n a b c\n한글 x + y + z\n1.1.1.1  \t \n",
    )
    add(
        "list, bytes of no text",
        "list",
        client=CLIENT.replace("get*) cat", "get*) printf 'a\\xff b\\n'; cat"),
    )
    fails = {"without the server": "echo 'Failed to access socket path: /var/run/fail2ban/fail2ban.sock. Is fail2ban running?' >&2; exit 255\n", "in standard output": "echo 'Sorry but the jail does not exist'; exit 1\n",
             "without a word": "exit 7\n", "in blanks": "echo ' ' >&2; exit 7\n", "by a signal": "kill -KILL $$\n"}  # fmt: skip
    for name, client in fails.items():
        for args in (("list",), ("unban", "192.0.2.7"), ("ban", "192.0.2.7")):
            add(f"{args[0]} fails {name}", *args, client=client)
    add("list fails at a jail", "list", client=CLIENT.replace("get*)", "get*) echo no >&2; exit 1; "))
    add("list hangs", "list", client="exec sleep 45\n", env={"JUDGE_PACE": "10"})
    add("no fail2ban", "list", fakes="")
    for text in ("1\n", "0\n", "", " 3 \n", "1_0", "x\n"):
        add(
            f"unban says {text!r}",
            "unban",
            "192.0.2.7",
            unbanned=text,
            uncaught="cluster-bans" if text == "x\n" else "",
        )
    good = ("192.0.2.7", " 2001:DB8::5 ", "2001:db8:0:0:0:0:0:5", "::", "::1", "1::", "::ffff:192.0.2.7", "::192.0.2.7", "1:0:0:2:0:0:0:3", "1:0:0:2:0:0:3:4", "1:2:3:4:5:6:7::", "::2:3:4:5:6:7:8", "1:2:3:4:5:6:192.0.2.1",
            "fe80::1%eth0", "::ffff:192.0.2.7%eth0", "0:0:1::", "ABCD:EF01:2345:6789:abcd:ef01:2345:6789", "0.0.0.0", "255.255.255.255")  # fmt: skip
    bad = ("", "192.0.2", "192.0.2.0/24", "-h", "host.example", "192.0.2.256", "192.0.02.1", "192.0.2.1.", "1.2.3.٤", "0x7f.1.1.1", "1::2::3", ":::", ":1", "1:", "1:2:3:4:5:6:7:8:9", "1:2:3:4:5:6:7:8::", "12345::", "g::", "fe80::1%", "fe80::1%a%b",
           "::1/128", "::ffff:192.0.2", "it's", "192.0.2.7 192.0.2.8", "+1.2.3.4", "1.2.3.4%eth0", "​::1")  # fmt: skip
    for text in (*good, *bad):
        add(f"unban {text!r}", "unban", text)
    add("ban each good one", "ban", *good)
    add(
        "ban what the jail ignores",
        "ban",
        "192.0.2.7",
        "198.51.100.9",
        "127.0.0.1",
        "2001:DB8::5",
        "::1",
        "2001:db8:1:2::3",
        "::ffff:127.0.0.1",
    )
    add("ban only what the jail ignores", "ban", "198.51.100.9")
    add("ban one of no shape", "ban", "192.0.2.7", "192.0.2.0/24")
    add("ban the same twice", "ban", "192.0.2.7", "192.0.2.7")
    odd = "ignored: e 10.0.0.0/33 10.0.0.0/8x x/24 10.1.0.0/255.255.0.0 a10.2.0.0/16 10.3.0.0/16,10.4.0.0/16 10.5.6.7/16　fd00::/7\n::/0/0 1.2.3/8 10.6.0.0/08 10.7.0.0/٨ 0/0"
    ours = [f"10.{i}.1.1" for i in range(10)]
    add("ban beside an odd list of the ignored", "ban", *ours, "fd12::1", "fe80::1%a", "8.8.8.8", ignored=odd)
    add("ban beside an empty list", "ban", *ours, ignored="No IP address/network is ignored\n")
    add("ban beside everything", "ban", *ours, "::1", ignored="0.0.0.0/0\n")
    add("as many as one request takes", "ban", *[f"192.0.2.{i}" for i in range(100)])
    add("one more than one request takes", "ban", *[f"192.0.2.{i}" for i in range(101)])

    for args in (
        (),
        ("list", "x"),
        ("unban",),
        ("unban", "a", "b"),
        ("ban",),
        ("stop",),
        ("serve", "list"),
        ("--help",),
        ("",),
    ):
        add(f"words: {args}", *args)
    for asked in (None, "", "list", " list ", "list x", "unban 192.0.2.7", "unban '192.0.2.7'", 'unban "2001:DB8::5"', "unban", "unban a b", "ban 192.0.2.7 192.0.2.8", "ban" + " 192.0.2.7" * 100, "ban" + " 192.0.2.7" * 101, "status", "serve", "list; id",
                  "unban $(id)", "it\\'s", "한글"):  # fmt: skip
        add(f"served {asked[:30] if asked else asked!r}{len(asked or '')}", "serve", asked=asked)
    for asked in ("list 'x", 'unban "', "list \\"):
        add(f"served, cut short {asked!r}", "serve", asked=asked)
    r = random.Random(5)
    parts = ("0", "1", "a", "FFFF", "00ab", "", "", "12345", "1.2.3.4", "g", "%x")
    for i in range(80):
        text = ":".join(r.choice(parts) for _ in range(r.randint(2, 9)))
        add(f"made up {i} {text}", "unban", text)
    for i in range(20):
        nets = " ".join(
            f"{r.randint(0, 3)}.{r.randint(0, 255)}.0.{r.randint(0, 255)}/{r.randint(0, 34)}"
            if r.random() < 0.6
            else f"{r.randint(0, 3):x}:{r.randint(0, 9)}::/{r.randint(0, 40)}"
            for _ in range(4)
        )
        asked = [f"{r.randint(0, 3)}.{r.randint(0, 255)}.0.1" for _ in range(6)] + [
            f"{r.randint(0, 3):x}:{r.randint(0, 9)}::7" for _ in range(6)
        ]
        add(f"made up networks {i}", "ban", *asked, ignored=nets)
    return sorted(out, key=lambda case: "hangs" in case.name)


BREAKS = [
    ("bans", "told = declared(path) if of_site else {}", "told = declared(path)"),
    ("bans", "{address(ip): (day,", "{ip: (day,"),
    ("bans", 'b["since"], b["note"] = known', 'b["note"] = known[1]'),
    ("bans", 'line.split(":", 1)[1].split(",")', 'line.split(":")[-1].split(",")'),
    ("bans", 'rest.split(" + ", 1)[0].strip()', 'rest.split(" + ", 1)[0]'),
    ("bans", "(e.stderr or e.stdout or '').strip() or e.returncode", "(e.stderr or '').strip() or e.returncode"),
    ("bans", "TIMEOUT = 30", "TIMEOUT = 300"),
    ("bans", "class Unanswered(NoAnswer, Error)", "class Unanswered(Error, NoAnswer)"),
    ("bans", "ipaddress.ip_address(text.strip())", "ipaddress.ip_address(text)"),
    ("bans", "(?=\\s|$)", ""),
    ("bans", 'getattr(ip, "ipv4_mapped", None) or ip', "ip"),
    ("bans", "if not any(ipaddress.ip_address(ip) in n for n in ignored)", "if True"),
    ("bans", "    if ips:\n        run(", "    if True:\n        run("),
    ("bans", "MOST = 100", "MOST = 101"),
    ("bans", '"unban": (1,)', '"unban": (1, 2)'),
    ("bans", 'if args == ["serve"]:', 'if args[:1] == ["serve"]:'),
    ("bans", ".strip() or 0)", " or 0)"),
    ("bans", "return ipaddress.ip_network(text, strict=False)", "return ipaddress.ip_network(text)"),
    ("bot_serve", 'return shlex.split(original or "")', 'return (original or "").split()'),
]  # fmt: skip
