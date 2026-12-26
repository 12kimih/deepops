"""What the cases of the storage programs share: a file system's commands that answer from the
case's own files (judge/fakes/storage), and trees with chosen times and owners."""

import os

from judge import TRACEBACK, Case

# Later than any real change time, which no test can choose: what the cases call used or unused
# goes by the times they set, and a file made while the test runs is long unused.
NOW = 2_100_000_000
DAY = 86400


def fault(program):
    """A mask: how each language says a fault nobody caught (judge.Case.uncaught, for cases of
    which nobody says beforehand whether they end so)."""
    return (
        TRACEBACK.pattern.decode(),
        f"{program}: ",
        "a fault nobody caught: the Python says it with a traceback, the Rust in one line",
    )


def filled(directory):
    """Puts the directory's name into the texts that ask for it."""
    for path in directory.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            if b"{dir}" in data:
                path.write_bytes(data.replace(b"{dir}", str(directory).encode()))


def case(name, program, args, files, *, host=(), prepare=None, env=None, masks=(), **more):
    """A case at NOW whose files name their directory; HOST is lines, or a function giving some."""

    def ready(directory):
        filled(directory)
        if prepare:
            prepare(directory)

    return Case(name=name, program=program, args=args, files=files, fakes="storage", prepare=ready, host=host,
                env={"JUDGE_NOW": str(NOW), **(env or {})}, masks=masks, **more)  # fmt: skip


def aged(path, days, *, read=None):
    """Sets PATH as last used so many DAYS before NOW, read READ days before where that differs."""
    written = NOW - days * DAY
    os.utime(path, (written if read is None else NOW - read * DAY, written), follow_symlinks=False)


# A file replaced at once: the name of the new one beside it.
RENAMED = (r"/\.([^/\n]+)-[a-z0-9_]{5,}: ", r"/.\1-random: ", "a temporary name is random")


def own_words(cases, program):
    """CASES in which the Python ends with an error of its own workings: that both end so counts,
    not the words."""
    words = (
        rf"{program}: .*",
        f"{program}: why",
        "a fault of the Python's own workings has no words to keep",
    )
    for one in cases:
        one.masks = (*one.masks, words)
    return cases
