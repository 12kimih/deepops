"""log-search-queue: what waits on disk in rsyslog's queue to the log search."""

import random

from devices import failing_writes
from judge import Case

USUAL = {"q/logs.00000001": "x" * 1000, "q/logs.00000002": "y" * 24, "q/logs.qi": "state", "q/logs": "z", "q/logs.x1": "no", "q/logs2.00000001": "other", "q/xlogs.00000001": "other"}  # fmt: skip


def cases():
    out = []

    def add(name, args=("log.prom", "q/logs", "5000"), files=None, **kw):
        out.append(Case(name, "log_search", args, {}, USUAL if files is None else files, **kw))

    for args in ((), ("-h",), ("log.prom",), ("log.prom", "q/logs"), ("log.prom", "q/logs", "5000"), ("log.prom", "q/logs", "5000", "x"), ("{dir}/log.prom", "{dir}/q/logs", "5000")):  # fmt: skip
        add(f"arguments {args}", args)
    for most in ("0", "000", "007", "-5", "5.5", "", " 5", "5 ", "1e3", "٣", "०", "²", "9" * 30, "0" * 5 + "12", "+5", "1_0"):  # fmt: skip
        add(f"at most {most!r}", ("log.prom", "q/logs", most))
    for name, queue, files in (
        ("nothing queued", "q/logs", {"q/x": ""}), ("no directory", "none/logs", {}), ("a directory that is a file", "q/logs/x", None), ("here", "logs", {"logs.1": "abc", "logs.2x": "de", "logs.": "f", "logs..1": "g"}), ("a hidden queue", "q/.logs", {"q/.logs.1": "abc", "q/logs.1": "x"}),
        ("a name of a pattern", "q/l*[1]?", {"q/l*[1]?.1": "abc", "q/la1b.1": "no"}), ("a directory of a pattern", "q[1]/logs", {"q[1]/logs.1": "abc", "q1/logs.1": "no"}), ("no name", "q/", {"q/.1": "abc", "q/x.1": "no"}), ("a name of Korean", "q/로그", {"q/로그.1": "abc"}),
        ("digits of others", "q/logs", {"q/logs.٣": "abc", "q/logs.1": "x"}), ("names that go on", "q/logs", {"q/logs.1.gz": "abc", "q/logs.12345678901": "de"}), ("two slashes", "q//logs", None), ("the parent's", "q/../q/logs", None),
    ):  # fmt: skip
        add(name, ("log.prom", queue, "5000"), files)

    def odd(top):
        (top / "q/logs.3").symlink_to("logs.00000001")
        (top / "q/logs.4").symlink_to("nowhere")
        (top / "q/logs.5").mkdir()
        (top / "q/logs.5/x").write_text("")

    add("links and directories", prepare=odd, masks=((r"(?<=log_search_queue_bytes ).*|(?<=log_search_queue_bytes\{\} ).*", "N", "a directory's own size is its filesystem's"),))  # fmt: skip
    add("links", prepare=lambda top: (top / "q/logs.3").symlink_to("logs.00000001"))
    add("a link to nothing", prepare=lambda top: (top / "q/logs.4").symlink_to("nowhere"))
    add("a link to itself", prepare=lambda top: (top / "q/logs.4").symlink_to("logs.4"))
    add("a directory that may not be read", prepare=lambda top: (top / "q").chmod(0))
    add("a directory that may not be entered", prepare=lambda top: (top / "q").chmod(0o400))
    add("a textfile that cannot be", ("none/log.prom", "q/logs", "5"))
    for name, lines in failing_writes("log.prom"):
        add(name, host=lines)
    r = random.Random(1)
    for n in range(20):
        files = {f"q/{r.choice(('logs', 'log', 'logs.'))}.{r.choice(('1', '02', 'qi', '9z', ''))}{i}": "x" * r.randint(0, 5000) for i in range(r.randint(0, 9))}  # fmt: skip
        add(f"made up {n}", files={"q/x": "", **files})
    return out


BREAKS = [
    ("log_search", '".[0-9]*"', '".*"'),
    ("log_search", "glob.escape(queue)", "queue"),
    ("log_search", "except FileNotFoundError:", "except OSError:"),
    ("files", "        except (FileNotFoundError, NotADirectoryError):\n            continue", "        except OSError:\n            continue"),
    ("log_search", "or int(argv[2]) == 0", ""),
    ("log_search", "argv[2].isdecimal()", "argv[2].isdigit()"),
    ("log_search", "total += os.stat(path).st_size", "total += os.lstat(path).st_size"),
    ("log_search", 'key("log_search_queue_max_bytes")', 'key("log_search_queue_most_bytes")'),
]  # fmt: skip
