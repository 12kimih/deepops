"""journald (and tmpfiles_age): the journal's head entries, and trees with ages of every kind."""

import os
import random
import socket
from pathlib import Path

import world
from devices import ENV, answers
from judge import NOW, Case

DAY = 86400
HEADER = """File path: /var/log/journal/m/system.journal
Head sequential number: 29546867 (1c2d973)
Head realtime timestamp: Fri 2026-11-27 21:24:40 KST (6614124e775da)
Tail realtime timestamp: Fri 2026-11-27 22:01:13 KST (66141a79caeb9)
File path: /var/log/journal/m/system@x-0000000001bdff6b-0006613d18c8c343.journal
Head sequential number: 29228907 (1bdff6b)
Head realtime timestamp: Fri 2026-11-27 16:34:56 KST (6613d18c8c343)
Tail realtime timestamp: Fri 2026-11-27 18:09:26 KST (6613e6abdbfd3)
"""


def said(text, status=0, err=""):
    return f"cat <<'EOF'\n{text}\nEOF\nprintf '%s' '{err}' >&2\nexit {status}\n"


def aged(entries):
    """A preparation: ENTRIES, {path: (age of the write, of the last use, of the change in days,
    mode or kind)}, made in the run's directory, the deepest first aged; and the host's lines
    that give each the two times that are not ours to keep: its change, which nobody can set,
    and its last use, which whoever lists a directory moves to the clock's now."""

    lines = {}

    def prepare(top):
        for name, (*_, kind) in entries.items():
            path = top / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if kind == "dir":
                path.mkdir(exist_ok=True)
            elif kind == "fifo":
                os.mkfifo(path)
            elif kind == "socket":
                here = os.open(path.parent, os.O_PATH)
                with socket.socket(socket.AF_UNIX) as s:
                    s.bind(f"/proc/self/fd/{here}/{path.name}")
                os.close(here)
            elif isinstance(kind, str):
                path.symlink_to(kind)
            else:
                path.write_text("x")
                path.chmod(kind)
        for name, (written, used, *_) in sorted(entries.items(), key=lambda e: -e[0].count("/")):
            times = (NOW - used * DAY + 0.75, NOW - written * DAY + 0.25)
            os.utime(top / name, times, follow_symlinks=False)
        lines[top] = [
            f"?{time}\t{(top / name).lstat().st_ino}\t{int(NOW - days * DAY)}"
            for name, (_, used, changed, _) in entries.items()
            for time, days in (("changed", changed), ("used", used))
        ]

    return prepare, lines.pop


F, D = 0o644, "dir"
TREE = {
    "logs/n1": (0, 0, 0, D), "logs/n1/a": (200, 0, 200, D), "logs/n1/a/syslog.log": (200, 0, 200, F), "logs/n1/b": (100, 100, 100, D), "logs/n1/b/syslog.log": (100, 90, 110, F),
    "logs/n1/c": (0, 0, 0, D), "logs/n1/c/new.log": (0, 0, 0, F), "logs/gone": (300, 0, 300, D), "logs/empty": (250, 240, 230, D), "logs/first": (400, 390, 380, F),
    "logs/n1/sticky": (500, 500, 500, 0o1644), "logs/n1/pipe": (260, 255, 250, "fifo"), "logs/n1/socket": (600, 600, 600, "socket"), "logs/n1/link": (270, 265, 262, "../first"),
    "logs/n1/lost link": (275, 266, 263, "nowhere"), "logs/김 로그": (220, 210, 205, D), "logs/.hidden": (290, 280, 270, F),
}  # fmt: skip


def cases():
    out = []

    def add(name, args=("j.prom", "14"), script=said(HEADER), files=None, **kw):
        out.append(
            Case(
                name,
                "journald",
                args,
                {**ENV, **kw.pop("env", {})},
                {**answers(journalctl=script), **(files or {})},
                fakes=kw.pop("fakes", "devices"),
                **kw,
            )
        )

    for args in ((), ("j.prom",), ("j.prom", "soon"), ("j.prom", "0"), ("j.prom", "-3"), ("j.prom", "nan"), ("j.prom", "14", "x", "y"), ("-h",), ("j.prom", ""),
                 ("j.prom", "0.5"), ("j.prom", "1e2"), ("j.prom", " 7 "), ("j.prom", "1_0"), ("j.prom", "3.14159"), ("j.prom", "+2.")):  # fmt: skip
        add(f"arguments {args}", args)
    add("days without end", ("j.prom", "inf"))
    for name, text in {
        "none": "No journal files were found.", "nothing": "", "a file without entries": HEADER.replace("(6613d18c8c343)", "(0)"), "all without": HEADER.replace("6614124e775da", "0").replace("6613d18c8c343", "0"),
        "no clock in it": HEADER.replace("Head realtime", "Head other"), "a word for a number": HEADER.replace("(6613d18c8c343)", "(xyz)"), "capitals": HEADER.replace("6613d18c8c343", "6613D18C8C343"),
        "more after it": HEADER.replace("(6613d18c8c343)", "(6613d18c8c343) x"), "two in one": HEADER.replace("Tail realtime", "Head realtime"), "before a path": "Head realtime timestamp: x (1)\n" + HEADER,
        "one microsecond": HEADER.replace("6613d18c8c343", "1"), "a large one": HEADER.replace("6613d18c8c343", "ffffffffffff").replace("6614124e775da", "1fffffffffffff"), "odd ends": HEADER.replace("\n", "\r\n"),
        "two parentheses": HEADER.replace("KST (6613d18c8c343)", "(KST) (6613d18c8c343)"),
    }.items():  # fmt: skip
        add(f"a header with {name}", script=said(text))
    add("journalctl fails", script=said("", 1, "Failed to open: 권한 없음"))
    add("journalctl fails without a word", script="exit 4")
    add("journalctl killed", script="kill -9 $$")
    add("no journalctl", fakes="")
    add("an unwritable textfile", ("none/j.prom", "14"))
    add("a textfile over a directory's place", ("answers/journalctl/j.prom", "14"))
    add("another clock", env={"JUDGE_NOW": "1000000000"})
    rules = {
        "by writing": "e logs - - - mM:90d", "by use": "e logs - - - amAM:90d", "by default": "e logs - - - 90d", "by change": "e logs - - - cC:90d", "files alone": "e logs - - - m:90d", "directories alone": "e logs - - - M:90d",
        "by birth alone": "e logs - - - bB:90d", "by birth and writing": "e logs - - - bm:90d", "all": "e logs - - - abcmABCM:90d", "the first level kept": "e logs - - - ~mM:90d", "the first level kept, default": "D logs 0000 root root ~30d",
        "one that is a file": "e logs/first - - - 1d", "a link to a directory": "e there - - - 1d", "one that is not there": "e nothing - - - 1d", "a pattern": "e logs/n* - - - mM:1d", "a pattern of all": "e logs/* - - - mM:1d",
        "a pattern of a set": "e log[a-s]/[!n]* - - - mM:1d", "a pattern below": "e */n1/? - - - mM:1d", "hidden ones by a pattern": "e logs/.h* - - - mM:1d", "a name in Korean": "e logs/김* - - - mM:1w",
    }  # fmt: skip
    prepare, host = aged(TREE)

    def linked(top):
        prepare(top)
        (top / "there").symlink_to("logs/n1")

    for name, text in rules.items():
        add(
            f"a rule {name}",
            ("j.prom", "14", "conf/*.conf"),
            files={"conf/x.conf": text + "\n"},
            prepare=linked,
            host=host,
        )

    def elsewhere(top):
        """The oldest file that counts is on another filesystem."""
        return [*host(top), f"device\t{(top / 'logs/n1/a/syslog.log').lstat().st_ino}"]

    add(
        "an entry of another filesystem",
        ("j.prom", "14", "conf/*"),
        files={"conf/x.conf": "e logs/n1/* - - - mM:90d\n"},
        prepare=linked,
        host=elsewhere,
    )
    alone, alone_changes = aged({"dirs/x": (250, 240, 230, D), "dirs/y": (260, 245, 200, D)})
    add(
        "empty directories by default",
        ("j.prom", "14", "conf/*"),
        files={"conf/x.conf": "e dirs - - - 90d\n"},
        prepare=alone,
        host=alone_changes,
    )
    # A file server that is gone (world.py, dead): a rule's own path there names it, and one that is
    # only mounted below a rule's directory is passed over.
    kept = [["/logs/n1/x", "file", {"mtime": NOW - 100 * DAY}], ["/way", "link", {"to": "/dead/logs"}], ["/run/prom", "dir", {}]]  # fmt: skip
    for name, path in {"its directory": "/dead", "a directory in it": "/dead/logs", "a pattern in it": "/dead/*", "a link into it": "/way", "a pattern with a link into it": "/wa[xy]", "one mounted below": "/logs"}.items():  # fmt: skip
        spec = {"ids": "range", "root": True, "dead": ["/dead", "/logs/n1/m"], "programs": {"journalctl": said(HEADER)}, "tree": [*kept, ["/etc/ages/x.conf", "file", {"text": f"e {path} - - - mM:90d\n"}]]}  # fmt: skip
        out.append(Case(f"a server that is gone, {name}", "journald", ("/run/prom/j.prom", "14", "/etc/ages/*.conf"), files=world.files(spec), fakes="",
                        through=world.THROUGH, env={"PATH": "/usr/sbin:/usr/bin", "JUDGE_PACE": "10", "JUDGE_NOW": str(NOW)}))  # fmt: skip
    ages = (
        "90d",
        "2w",
        "1h30min",
        "1h 30min",
        "45",
        "1.5d",
        "0",
        "-",
        "",
        "0s",
        "3us",
        "250ms",
        "1week2days",
        "5minutes",
        "10hr",
        "7sec",
        "2weeks1day3hours",
        "~-",
        "~~1d",
        "m:-",
        "mM:0",
        "1m1m",
    )
    lines = "".join(f"d logs/{n} 0755 root root {age}\n" for n, age in enumerate(ages) if " " not in age)
    lines += "".join(
        f"{kind} kind/{n} - - - 1d x\n"
        for n, kind in enumerate(
            (
                "d",
                "D!",
                "e-",
                "v",
                "q",
                "Q=",
                "C+",
                "x",
                "X",
                "r",
                "R",
                "f",
                "z",
                "d!-",
                "#d",
                "dd",
                "D^~",
                "",
            )
        )
    )
    lines += '# a comment - - - - 1d\n\n e indented - - - 2d\ne short - - -\ne\tby\ttabs\t-\t-\t3d\ne "a quote" - - - - 1d\ne back\\slash - - - 4d\n'
    add(
        "lines of every kind",
        ("j.prom", "14", "conf/*.conf"),
        files={
            "conf/x.conf": lines,
            "conf/y.conf": "e logs/0 - - - 1d\n",
            "conf/z.txt": "e txt - - - 1d\n",
            "conf/.h.conf": "e hidden - - - 1d\n",
        },
    )
    add("no rule files", ("j.prom", "14", "none/*.conf"))
    add("a rule file by its name", ("j.prom", "14", "conf/x.conf"), files={"conf/x.conf": lines})
    add(
        "a rule file that is a directory",
        ("j.prom", "14", "conf/*"),
        files={"conf/x.conf": "e logs/0 - - - 1d\n", "conf/d/x": ""},
    )
    for age in ("soon", "1y", "5 d", "1d!", "-3d", "1,5d", "d"):
        add(
            f"an age of {age}",
            ("j.prom", "14", "conf/*"),
            files={"conf/x.conf": f"e logs - - - {age}\n"},
            uncaught="journal-retention" if age not in ("5 d", "-") else "",
        )

    def closed(top):
        prepare(top)
        (top / "logs/n1/a").chmod(0)
        (top / "logs/empty").chmod(0)

    add(
        "directories nobody may read",
        ("j.prom", "14", "conf/*"),
        files={"conf/x.conf": rules["by writing"]},
        prepare=closed,
        host=host,
    )
    server = {
        "tree/n1/2026-12-24/syslog.log": (1, 1, 1, F), "tree/n1/2026-12-25/syslog.log": (2, 2, 2, F), "tree/n1/2026-12-26/syslog.log": (3, 3, 3, F),
        "tree/n2/2026-12-25/syslog.log": (0.5, 0, 0, F), "tree/n2/2026-12-26/other.log": (0, 0, 0, F), "tree/n3/2026-12-26/other.log": (0, 0, 0, F), "tree/n4": (0, 0, 0, D),
        "tree/n5/2026-12-26x/syslog.log": (0, 0, 0, F), "tree/n5/latest/syslog.log": (0, 0, 0, F), "tree/n5/2026-1-01/syslog.log": (0, 0, 0, F), "tree/n5/2026-11-02/syslog.log": (55, 0, 0, F),
        "tree/n6/2026-12-26/syslog.log": (7, 0, 0, "../../n1/2026-12-24/syslog.log"), "tree/n7/2026-12-26/syslog.log": (9, 0, 0, D), "tree/a file": (0, 0, 0, F), "tree/노드 \"8\"/2026-12-26/syslog.log": (4, 4, 4, F),
        "second/n1/2026-12-26/syslog.log": (6, 6, 6, F), "second/n9/٢٠٢٦-12-26/syslog.log": (8, 8, 8, F),
    }  # fmt: skip
    stood, its_host = aged(server)

    def shut(top):
        stood(top)
        (top / "tree/n1").chmod(0)
        (top / "tree/n2/2026-12-25").chmod(0)

    def barred(top):
        stood(top)
        (top / "tree").chmod(0)

    def unread(top):
        stood(top)
        (top / "conf/deepops-rsyslog-server.conf").chmod(0)

    rule = "conf/deepops-rsyslog-server.conf"
    for name, text, made in (
        ("the log server's tree", "e tree - - - mM:90d\n", stood),
        ("the log server's two trees", "e tree - - - mM:90d\ne second - - - mM:30d\n", stood),
        ("the log server's trees the other way", "e second - - - mM:90d\ne tree - - - mM:30d\n", stood),
        ("the log server's tree without an age", "e tree - - - -\nd tree 0750 root adm\n", stood),
        ("a log server's tree that is not there", "e nothing - - - mM:90d\n", stood),
        ("a log server's tree by a pattern", "e t* - - - mM:90d\n", stood),
        ("a log server's tree partly closed", "e tree - - - mM:90d\n", shut),
        ("a log server's tree nobody may read", "e tree - - - mM:90d\n", barred),
        ("a log server's tree nobody may read, by a pattern", "e tree/n* - - - mM:90d\n", barred),
        ("a log server's rule nobody may read", "e tree - - - mM:90d\n", unread),
        ("a log server's rule of no age", "e tree - - - soon\n", stood),
    ):
        add(
            name,
            ("j.prom", "14", "conf/*.conf"),
            files={rule: text, "conf/x.conf": "e second - - - mM:1d\n"},
            prepare=made,
            host=its_host,
            uncaught="journal-retention" if "of no age" in name else "",
        )
    add("another file's rule on the same tree", ("j.prom", "14", "conf/*"), files={"conf/x.conf": "e tree - - - mM:90d\n"}, prepare=stood, host=its_host)  # fmt: skip
    many = {f"logs/{n:03}/{m}": (n + m, n, m, F) for n in range(20) for m in range(6)}
    made, changes = aged(many)
    add(
        "many entries",
        ("j.prom", "14", "conf/*"),
        files={"conf/x.conf": rules["by default"]},
        prepare=made,
        host=changes,
    )
    for seed in range(40):
        r = random.Random(seed)
        entries = {}
        for _ in range(r.randint(1, 25)):
            folder = "/".join(["logs", *(r.choice("abc") for _ in range(r.randint(0, 3)))])
            if entries.get(folder, (D,))[-1] == D:
                entries.setdefault(
                    f"{folder}/{r.randint(0, 9)}",
                    (*(r.randint(0, 400) for _ in range(3)), r.choice((F, F, F, D, "fifo", 0o1600, "x"))),
                )
        prepared = aged(
            {
                **{
                    str(p): (*(r.randint(0, 400) for _ in range(3)), D)
                    for name in entries
                    for p in Path(name).parents
                    if str(p) not in (".", "logs")
                },
                **entries,
            }
        )
        by = "".join(r.sample("abcmABCM", r.randint(1, 5)))
        add(
            f"made up {seed}",
            ("j.prom", "14", "conf/*"),
            files={"conf/x.conf": f"e logs - - - {r.choice(('', '~'))}{by}:30d\n"},
            prepare=prepared[0],
            host=prepared[1],
        )
    return out


BREAKS = [
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    ('journald', '0 < days < math.inf', '0 < days'),
    ("journald", "not 0 < days", "not 1 <= days"),
    ("journald", "return min(heads) if heads else None", "return max(heads) if heads else None"),
    ("journald", "if real and int(real.group(1), 16):", "if real:"),
    ("journald", "int(days * 86400)", "int(days) * 86400"),
    ("journald", "if len(argv) == 3 else", "if len(argv) == 4 else"),
    ("journald", "{err or rc}", "{err}"),
    ("journald", "if _DAY.fullmatch(n))[-2:]", "if _DAY.fullmatch(n))[-1:]"),
    ("journald", "_DAY.fullmatch(n)", "_DAY.match(n)"),
    ("journald", "out[client] = max(times)", "out[client] = times[-1]"),
    ("journald", "os.path.basename(p) == LOG_SERVER_RULES", "p"),
    ("journald", "= int(when)", "= int(when) + 1"),
    ("tmpfiles_age", 'keep_first = age.startswith("~")', "keep_first = False"),
    ("tmpfiles_age", "if st.st_dev != dev:", "if False:"),
    ("tmpfiles_age", 'DEFAULT_DIR = "ABM"', 'DEFAULT_DIR = "ABCM"'),
    ("tmpfiles_age", 'DEFAULT_FILE = "abcm"', 'DEFAULT_FILE = "abm"'),
    ("tmpfiles_age", "st.st_mode & stat.S_ISVTX or", ""),
    ("tmpfiles_age", "stat.S_ISSOCK(st.st_mode)", "False"),
    ("tmpfiles_age", "return max(picked) if picked else None", "return min(picked) if picked else None"),
    ("tmpfiles_age", "and not _has_entries(child)", ""),
    ("tmpfiles_age", "for top in matching(rule.path):", "for top in [rule.path]:"),
    ("journald", "except (FileNotFoundError, NotADirectoryError):", "except OSError:"),
    ("tmpfiles_age", 'rstrip("!-=~^+")', 'rstrip("!-")'),
    ("tmpfiles_age", '"w": 604800', '"w": 60480'),
    ("tmpfiles_age", "return min(found) if found else None", "return found[0] if found else None"),
]  # fmt: skip
