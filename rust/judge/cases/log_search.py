"""log_search on made-up queue files of rsyslog's."""

from judge import Case

NAME = "log_search"
QUEUE = {"q/logs.00000001": "x" * 1000, "q/logs.00000002": "y" * 234, "q/logs.0": "", "q/logs.qi": "z" * 50, "q/logs": "z", "q/logs.1x": "12", "q/logs2.00000001": "no", "q/.logs.1": "no"}  # fmt: skip


def cases():
    out = []

    def add(name, args=("t.prom", "q/logs", "5000"), files=QUEUE, **more):
        out.append(Case(name, NAME, args, {}, files, fakes="", **more))

    for args in ((), ("t.prom", "q/logs"), ("t.prom", "q/logs", "0"), ("t.prom", "q/logs", "-5"), ("t.prom", "q/logs", "5x"), ("t.prom", "q/logs", ""), ("t.prom", "q/logs", "000"), ("t.prom", "q/logs", "007"), ("t.prom", "q/logs", "\u0665"), ("t.prom", "q/logs", "5", "6")):  # fmt: skip
        add(f"called with {' '.join(args) or 'nothing'}", args)
    add("a queue")
    add("by its whole path", ("{dir}/t.prom", "{dir}/q/logs", "5000"))
    add("no queue", files={})
    add("a queue in no directory", ("t.prom", "none/logs", "5000"))
    add("a queue of a pattern's own signs", ("t.prom", "q[1]/l*g?", "5000"), {"q[1]/l*g?.1": "12345", "q[1]/lxgx.1": "no", "q1/l*g?.1": "no"})  # fmt: skip
    add("one of the files a directory", files={**QUEUE, "q/logs.3/x": "12"}, masks=((r"queue_bytes\{\} \d+", "queue_bytes{} N", "a directory's size is its filesystem's"),))  # fmt: skip
    add("a file worked off meanwhile", prepare=lambda top: (top / "q/logs.9").symlink_to("gone"))
    add("one that leads to itself", prepare=lambda top: (top / "q/logs.9").symlink_to("logs.9"))
    add("a textfile there", files={**QUEUE, "t.prom": "old 1\n"})
    add("a textfile in no directory", ("none/t.prom", "q/logs", "5000"))
    return out


BREAKS = [
    ("log_search", '".[0-9]*"', '".*"'),
    ("log_search", "glob.escape(queue)", "queue"),
    ("log_search", "except FileNotFoundError:", "except IsADirectoryError:"),
    ("log_search", "or int(argv[2]) == 0", ""),
    ("log_search", "not argv[2].isdecimal()", "not argv[2]"),
]
