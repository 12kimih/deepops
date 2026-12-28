"""ssh-rate: the decision on every new login, by clocks and records of any kind, and what the
records leave in the metrics. A fault of it must let the login in, and never lock anyone out."""

import json
import random

from judge import NOW, Case, held_by_another

CONFIG = {"mode": "refuse", "window_minutes": 10, "warn_fraction": 0.6, "refuse_sessions": 5, "block_minutes": 10,
          "block_max_minutes": 1440, "block_factor": 2, "repeat_hours": 24, "exempt_users": ["boss"],
          "state_dir": "{dir}/state", "textfile": "{dir}/out/ssh-rate.prom", "docs_url": "https://docs.example.org/ssh"}  # fmt: skip
PASSWD = """root:x:0:0::/root:/bin/bash
svc:x:120:120::/:/bin/false
bot:x:5100:5100::/:/bin/false
kim:x:5000:5000::/home/kim:/bin/bash
lee:x:5001:5001::/home/lee:/bin/bash
boss:x:5002:5002::/home/boss:/bin/bash
"""
HOST = ("?path\t/etc/login.defs\t{dir}/login.defs", "?passwd\t{dir}/passwd")
SITE = {"service_uids": [5100]}
PAM = {"PAM_SERVICE": "sshd", "PAM_USER": "kim"}


def text(value):
    return value if isinstance(value, (str, bytes)) else json.dumps(value)


def run(
    name,
    act,
    record=None,
    *,
    login="kim",
    at=None,
    config=None,
    files=None,
    args=None,
    host=(),
    env=None,
    whole=None,
    **more,
):
    """The act on a host whose record of LOGIN holds RECORD, with CONFIG's changes to the config
    (None takes a key out), or WHOLE for it."""
    settings = {k: v for k, v in {**CONFIG, **(config or {})}.items() if v is not None}
    given = {"config.json": text(settings if whole is None else whole), "passwd": PASSWD,
             "login.defs": "UID_MIN 1000\nUID_MAX 60000\n", "site.json": json.dumps(SITE)}  # fmt: skip
    if record is not None:
        given[f"state/{login}"] = text(record)
    return Case(name=name, program="ssh_rate", args=args or ("{dir}/config.json", act), fakes="", files={**given, **(files or {})},
                host=(*HOST, *host), env={**PAM, "PAM_USER": login, "CLUSTER_TOOLS_SITE": "{dir}/site.json",
                                          **({} if at is None else {"JUDGE_NOW": str(at)}), **(env or {})}, **more)  # fmt: skip


def opened(*ago, **more):
    return {"sessions": [NOW - t for t in ago], **more}


def blocked(start, until, repeats=0, sessions=(), refused=()):
    """A record of a block that began START seconds ago and ends in UNTIL."""
    return {"sessions": [float(NOW - t) for t in sessions], "refused": [float(NOW - t) for t in refused],
            "blocked_until": float(NOW + until), "block_start": float(NOW - start), "repeats": repeats}  # fmt: skip


RECORDS = {
    "nothing": None,
    "an empty file": "",
    "four sessions": opened(1, 2, 3, 4),
    "five sessions": opened(1, 2, 3, 4, 5),
    "seven sessions": opened(1, 2, 3, 4, 5, 6, 7),
    "five, one at the window's edge": opened(1, 2, 3, 4, 600),
    "five, one just within": opened(1, 2, 3, 4, 599),
    "fractions of a second": opened(0.25, 0.5, 1.125, 2.0625, 599.999),
    "sessions of the future": opened(-1, -2, -3, -600, -7200),
    "blocked": blocked(60, 540, sessions=(61, 62, 63, 64, 65), refused=(60,)),
    "blocked, about to stay out longer": blocked(60, 540, refused=(4, 3, 2, 1)),
    "blocked, refused before the window": blocked(3600, 540, refused=(700, 650, 2, 1)),
    "blocked, near the cap": blocked(86000, 300, repeats=5, refused=(4, 3, 2, 1)),
    "blocked until tomorrow": blocked(60, 80000, repeats=9),
    "a block that ends now": blocked(600, 0, sessions=(601, 602, 603, 604, 605)),
    "a block just over": blocked(601, -1, sessions=(1, 2, 3, 602, 603)),
    "a loop after a block": blocked(700, -100, sessions=(1, 2, 3, 4, 5)),
    "a loop after a second block": blocked(700, -100, repeats=1, sessions=(1, 2, 3, 4, 5)),
    "a loop after a seventh block": blocked(700, -100, repeats=6, sessions=(1, 2, 3, 4, 5)),
    "a loop after a hundredth block": blocked(700, -100, repeats=99, sessions=(1, 2, 3, 4, 5)),
    "a loop at the end of the memory": blocked(90000, -86399, repeats=3, sessions=(1, 2, 3, 4, 5)),
    "a loop past the memory": blocked(90000, -86400, repeats=3, sessions=(1, 2, 3, 4, 5)),
    "sessions at the block's start": blocked(300, -10, sessions=(300, 300, 300, 300, 300)),
    "sessions before the block's start": blocked(300, -10, sessions=(301, 301, 301, 301, 301, 1)),
    "a block nobody remembers": blocked(200000, -190000),
    "a block remembered": blocked(5000, -4000, repeats=2),
}
BROKEN = ("[]", "5", "null", '"x"', "{", "{}", b"\xff", b"\xef\xbb\xbf{}", '{"sessions": 5}', '{"sessions": {"a": 1}}', '{"sessions": ["x", null, true, [], -1, 1e12, 1e400]}',
          '{"blocked_until": NaN, "sessions": [NaN, Infinity, -Infinity]}', '{"repeats": "2", "block_start": [], "blocked_until": true}',
          '{"repeats": 2.75, "block_start": 1, "blocked_until": 2}', '{"blocked_until": 99999999999999999999999}', "{} trailing",
          '{"sessions": [1798239999, 1798239998.5], "other": 1}', "\n {} \n",
          '{"blocked_until": -5, "block_start": -1, "sessions": [-1, -2, -3, -4, -5, -6]}')  # fmt: skip


def made_up(rng):
    n = rng.choice((0, 1, 3, 4, 5, 6, 12))
    ago = lambda most: round(rng.random() * most, rng.choice((0, 1, 3, 6)))  # noqa: E731
    record = blocked(ago(9000), rng.choice((ago(4000), -ago(4000), -ago(200000), 0)), rng.choice((0, 0, 1, 2, 5, 70)),
                     sorted((ago(1300) for _ in range(n)), reverse=True), sorted((ago(1300) for _ in range(rng.randrange(6))), reverse=True))  # fmt: skip
    config = {"window_minutes": rng.choice((1, 10, 30)), "refuse_sessions": rng.choice((1, 3, 5, 25)), "block_minutes": rng.choice((1, 10, 45)),
              "block_max_minutes": rng.choice((45, 60, 1440)), "block_factor": rng.choice((1, 1.5, 2, 1.1, 3)),
              "repeat_hours": rng.choice((0, 0.5, 24, 1.25)), "warn_fraction": rng.choice((0.1, 0.7, 0.9, 1)),
              "mode": rng.choice(("refuse", "refuse", "refuse", "warn"))}  # fmt: skip
    return record, config


def cases():
    found = []
    for name, record in RECORDS.items():
        for act in ("account", "session", "metrics"):
            found.append(run(f"{act}: {name}", act, record))
        found.append(run(f"lift: {name}", "lift", record, args=("{dir}/config.json", "lift", "kim")))
        found.append(
            run(f"where nobody is refused, metrics: {name}", "metrics", record, config={"mode": "warn"})
        )
    for number, record in enumerate(BROKEN):
        for act in ("account", "session", "metrics"):
            found.append(run(f"{act}: a broken record {number}", act, record))
    # Who is counted.
    many = opened(1, 2, 3, 4, 5, 6)
    for login in ("root", "svc", "bot", "boss", "gone", "lee", "", "a/b", "..", ".kim", "kim ", "학습"):
        for act in ("account", "session"):
            record = many if login and "/" not in login and not login.startswith(".") else None
            # An account of each name, but for those meant to have none: the name alone is refused.
            odd = "" if record or login == "gone" else f"{login}:x:5003:5003::/:/bin/bash\n"
            found.append(run(f"{act}: {login!r}", act, record, login=login, files={"passwd": PASSWD + odd}))
    for act in ("account", "session"):
        found += [
            run(f"{act}: another service", act, many, env={"PAM_SERVICE": "sudo"}),
            run(f"{act}: no service", act, many, env={"PAM_SERVICE": None}),
            run(f"{act}: no person", act, many, env={"PAM_USER": None}),
            run(f"{act}: a person's numbers begin later", act, many, files={"login.defs": "UID_MIN 5001\n"}),
            run(f"{act}: no login.defs", act, many, files={"login.defs": ""}),
            run(f"{act}: no site facts", act, many, login="bot", env={"CLUSTER_TOOLS_SITE": "{dir}/none.json"}),
            run(f"{act}: broken site facts", act, many, env={"CLUSTER_TOOLS_SITE": "{dir}/passwd"}),
            run(f"{act}: broken site facts, a system account", act, many, login="root", env={"CLUSTER_TOOLS_SITE": "{dir}/passwd"}),
            run(f"{act}: no directory yet", act, config={"state_dir": "{dir}/run/new/state"}),
            run(f"{act}: only counted", act, many, config={"mode": "warn"}),
            run(f"{act}: a file for the directory", act, config={"state_dir": "{dir}/passwd"}),
            run(f"{act}: a directory below a file", act, config={"state_dir": "{dir}/passwd/state"}),
            run(f"{act}: a link for the record", act, prepare=linked),
            run(f"{act}: a directory for the record", act, files={"state/kim/x": ""}),
            run(f"{act}: a record nobody may open", act, many, prepare=closed),
            run(f"{act}: the metrics took the file away meanwhile", act, many,
                host=("at\tstat\tkim\t1\trun\t/usr/bin/rm {dir}/state/kim",)),
            run(f"{act}: another file stands there meanwhile", act, many, files={"other": json.dumps(opened(9))},
                host=("at\tstat\tkim\t1\trun\t/usr/bin/mv {dir}/other {dir}/state/kim",)),
            run(f"{act}: nothing can be written", act, many, host=("at\twrite\tkim\t1\terrno\t28",)),
            run(f"{act}: nobody reads what it says", act, many, unread=True),
            run(f"{act}: near midnight", act, blocked(60, 540), at=NOW, env={"TZ": "Etc/GMT-3"}),
        ]  # fmt: skip
    for act in ("account", "session", "metrics", "lift"):  # a login goes on after so long: the gate's word
        args = {"args": ("{dir}/config.json", "lift", "kim")} if act == "lift" else {}
        found.append(
            run(
                f"{act}: another run has the record for good",
                act,
                many,
                **args,
                **held_by_another("state/kim", 10),
            )
        )
    # What is said of a refusal.
    for name, config in (
        ("no page", {"docs_url": ""}), ("no growth", {"block_factor": 1}), ("no memory", {"repeat_hours": 0}), ("neither", {"block_factor": 1, "repeat_hours": 0}),
        ("growth in fractions", {"block_factor": 1.5, "repeat_hours": 0.5}), ("a day at most", {"block_max_minutes": 15}),
        ("a longer window", {"window_minutes": 90, "refuse_sessions": 2}), ("one session at most", {"refuse_sessions": 1, "warn_fraction": 1}),
        ("a fraction as large as it goes", {"block_factor": 1.0, "repeat_hours": 24.0}), ("half a year's memory", {"repeat_hours": 1234567.5}),
    ):  # fmt: skip
        for act in ("account", "metrics"):
            found.append(run(f"{act}: {name}", act, RECORDS["a loop after a block"], config=config))
            found.append(
                run(
                    f"{act}: {name}, blocked",
                    act,
                    RECORDS["blocked, about to stay out longer"],
                    config=config,
                )
            )
    # Configs it cannot run with, and calls it does not know.
    for number, config in enumerate((
        {"mode": None}, {"mode": "stop"}, {"mode": 5}, {"window_minutes": 1.5}, {"window_minutes": True}, {"warn_fraction": None},
        {"warn_fraction": 1.2}, {"warn_fraction": 0}, {"warn_fraction": -1}, {"refuse_sessions": 0}, {"refuse_sessions": -3}, {"block_minutes": 0},
        {"block_minutes": 60, "block_max_minutes": 59}, {"block_factor": 0.9}, {"block_factor": "2"}, {"block_factor": None}, {"repeat_hours": -1}, {"repeat_hours": None}, {"exempt_users": "kim"},
        {"state_dir": None}, {"docs_url": None}, {"unknown": 1}, {"warn_sessions": 3}, {"_comment": "x"}, {"exempt_users": [5, None, "kim"]},
        {"mode": "stop", "warn_fraction": 7}, {"refuse_sessions": 10, "warn_fraction": 0.7}, {"refuse_sessions": 25, "warn_fraction": 0.9},
        {"refuse_sessions": 100, "warn_fraction": 0.07}, {"refuse_sessions": 100, "warn_fraction": 0.29},
    )):  # fmt: skip
        for act in ("account", "metrics"):
            found.append(run(f"{act}: config {number} {config}", act, many, config=config))
    for number, whole in enumerate(("", "{", "[]", b"\xff")):
        found.append(run(f"a config of no use {number}", "account", many, whole=whole))
    for number, args in enumerate((
        (), ("{dir}/config.json",), ("{dir}/config.json", "refuse"), ("{dir}/config.json", "account", "x"), ("{dir}/config.json", "lift"),
        ("{dir}/gone.json", "account"), ("{dir}/gone.json", "lift", "kim"), ("{dir}/config.json", "lift", ""), ("{dir}/config.json", "lift", "a/b"),
        ("{dir}/config.json", "lift", ".."), ("{dir}/config.json", "lift", "it's\n"), ("{dir}/config.json", "lift", "lee"),
        ("{dir}/config.json", "lift", "kim", "lee"), ("-h",), ("{dir}", "account"),
    )):  # fmt: skip
        found.append(run(f"called {number}: {args}", "", many, args=args))
    # Everybody's records at once.
    several = {f"state/{who}": text(record) for who, record in (
        ("kim", RECORDS["blocked"]), ("lee", opened(5, 6)), ("a-b.c", opened(1)), ("old", opened(5000)), ("Zed", blocked(9000, -8000)),
        ("late", blocked(900000, -800000)), ("it's \"x\"\\", opened(1)), (".hidden", "x"), ("학습", opened(2)), ("bad", "[")
    )}  # fmt: skip
    found += [
        run("metrics: everybody", "metrics", files=several),
        run("metrics: everybody, nobody refused", "metrics", files=several, config={"mode": "warn"}),
        run("metrics: nobody yet", "metrics"),
        run("metrics: no site facts", "metrics", files=several, env={"CLUSTER_TOOLS_SITE": "{dir}/none.json"}),
        run("metrics: broken site facts", "metrics", files=several, env={"CLUSTER_TOOLS_SITE": "{dir}/passwd"}),
        run("metrics: site facts of an older role", "metrics", files={**several, "site.json": "{}"}),
        run("metrics: site facts without a list", "metrics", files={**several, "site.json": '{"service_uids": 5}'}),
        run("metrics: nobody left", "metrics", files={"state/old": text(opened(5000))}),
        run("metrics: no memory of blocks", "metrics", files=several, config={"repeat_hours": 0, "block_factor": 1}),
        run("metrics: a directory among them", "metrics", files={**several, "state/dir/x": ""}),
        run("metrics: nowhere to write", "metrics", files=several, config={"textfile": "{dir}/passwd/x.prom"}),
        run("metrics: over an older file", "metrics", files={**several, "out/ssh-rate.prom": "old 1\n"}),
        run("metrics: no directory may be read", "metrics", files=several, prepare=unlisted),
        run("lift: the record cannot be taken away", "", many, args=("{dir}/config.json", "lift", "kim"),
            host=("at\tunlink\tkim\t1\terrno\t13",)),
    ]  # fmt: skip
    rng = random.Random(77)
    for number in range(400):
        record, config = made_up(rng)
        act = rng.choice(("account", "account", "account", "session", "metrics"))
        found.append(run(f"made up {number}: {act}", act, record, config=config))
    return found


def linked(at):
    (at / "state").mkdir()
    (at / "other").write_text("{}")
    (at / "state/kim").symlink_to("../other")


def closed(at):
    (at / "state/kim").chmod(0)


def unlisted(at):
    (at / "state").chmod(0o300)


BREAKS = [
    ("ssh_rate", "    service_uids()\n", ""),
    ("ssh_rate", "if not taken(self.fd, WAIT):", "if False:"),
    ("ssh_rate", "WAIT = 5\n", "WAIT = 4\n"),
    ("ssh_rate", 'if "/" in login or login.startswith("."):\n        return 0\n    return account', "return account"),
    ("ssh_rate", 'or not os.environ.get("PAM_USER"):', 'or os.environ.get("PAM_USER") is None:'),
    ("ssh_rate", "if now - t < window]", "if now - t <= window]"),
    ("ssh_rate", 'if now < data["blocked_until"]:', 'if now <= data["blocked_until"]:'),
    ("ssh_rate", 'if len(data["refused"]) >= refuse:', 'if len(data["refused"]) > refuse:'),
    ("ssh_rate", 'if t >= data["block_start"]]) >= refuse', 'if t > data["block_start"]]) >= refuse'),
    ("ssh_rate", 'if t >= data["block_start"]]) >= refuse', 'if t >= data["block_start"]]) > refuse'),
    ("ssh_rate", 'data["repeats"] + 1 if last_end', 'data["repeats"] + 2 if last_end'),
    ("ssh_rate", "now - last_end < cfg[\"repeat_hours\"] * HOUR else 0", "now - last_end <= cfg[\"repeat_hours\"] * HOUR else 0"),
    ("ssh_rate", "refused=[now], repeats=repeats", "refused=[], repeats=repeats"),
    ("ssh_rate", 'return min(grown, cfg["block_max_minutes"]) * MINUTE', 'return grown * MINUTE'),
    ("ssh_rate", "min(repeats, 64)", "min(repeats, 1)"),
    ("ssh_rate", '    data["refused"] = []\n    return True, data', '    return True, data'),
    ("ssh_rate", "* MINUTE, cap)", "* MINUTE, cap + 1)"),
    ("ssh_rate", "return REFUSE\n\n\ndef session", "return 1\n\n\ndef session"),
    ("ssh_rate", 'if cfg["mode"] != "refuse" or exempt(login, cfg):', 'if exempt(login, cfg):'),
    ("ssh_rate", 'if login in cfg["exempt_users"]:', 'if False:'),
    ("ssh_rate", "return is_service(account.pw_uid)", "return account.pw_uid < 1000"),
    ("ssh_rate", "if self._at_path():", "if True:"),
    ("ssh_rate", "0 <= value < NO_TIME", "value < NO_TIME"),
    ("ssh_rate", "if not n and until <= now and not remembered:", "if not n and until <= now:"),
    ("ssh_rate", 'if cfg["mode"] == "refuse" else 0', 'if True else 0'),
    ("ssh_rate", '        if login.startswith("."):\n            continue\n', ""),
    ("ssh_rate", 'max(len(data.get("sessions") or ()), cfg["refuse_sessions"])', 'len(data.get("sessions") or ())'),
    ("ssh_rate", "if factor <= 1 or not hours:", "if not hours:"),
    ("ssh_rate", "round(refuse * fraction, 9)", "refuse * fraction"),
    ("ssh_rate", 'os.environ.get("PAM_SERVICE") != "sshd"', 'os.environ.get("PAM_SERVICE") == ""'),
    ("ssh_rate", "0o700, exist_ok=True", "0o755, exist_ok=True"),
    ("ssh_rate", "os.O_NOFOLLOW, 0o600", "os.O_NOFOLLOW, 0o644"),
    ("ssh_rate", "        os.ftruncate(self.fd, 0)\n", ""),
    ("ssh_rate", "    except OSError:  # nobody reads it", "    except ValueError:  # nobody reads it"),
]  # fmt: skip
