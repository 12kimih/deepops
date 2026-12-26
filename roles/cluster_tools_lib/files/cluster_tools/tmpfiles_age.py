"""tmpfiles_age: how far back each of deepops' tmpfiles.d age rules lets its directory reach.

    rules(text)                -> [Rule], the age rules of a tmpfiles.d file
    oldest(rule, budget, root) -> Unix time of the oldest entry the rule keeps, or None
    values(paths, now)         -> {prom key: value} for the rules in PATHS (files)

A rule with an age (tmpfiles.d(5), "Age") removes what is older, by the timestamps its
age-by names, when systemd-tmpfiles-clean runs (daily). A rule that silently removes
nothing is seen only when the disk fills: the client log expiry counted access, which
every reader renews, and kept 500 days for 90 (2026-12). This measures each rule the
way systemd-tmpfiles 255 judges it (src/tmpfiles/tmpfiles.c dir_cleanup): entries on
the rule directory's own filesystem, an entry kept while any of its age-by times is
newer than the cutoff, a directory removed once empty, "~" keeping the first level, and
skipped as systemd skips them: sticky files, sockets and devices. Birth time is not read
(Python's stat gives none on Linux): it is never later than the change time, so it
counts only where age-by names birth without change, and then the age read here is at
most as old as systemd's. A tree past BUDGET entries is measured over the first BUDGET.

    tmpfiles_entries_since_seconds{path}   the oldest kept entry's newest age-by time
    deepops_tmpfiles_age_seconds{path}              the rule's age, as written

Python 3.9 or newer, standard library only.
"""

import os
import re
import stat
from collections import namedtuple

from . import cleanup, shares
from .files import matching
from .prom import key

# Lines whose age cleans (tmpfiles.d(5): "The age field only applies to lines starting
# with d, D, e, v, q, Q, C, x and X"; x and X exclude paths from cleaning).
CLEANING = ("d", "D", "e", "v", "q", "Q", "C")
DEFAULT_FILE = "abcm"
DEFAULT_DIR = "ABM"
BUDGET = 100000
_UNITS = {
    "us": 1e-6, "usec": 1e-6, "ms": 1e-3, "msec": 1e-3, "s": 1, "sec": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "minute": 60, "minutes": 60, "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400, "w": 604800, "week": 604800, "weeks": 604800,
}  # fmt: skip
_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]*)")

Rule = namedtuple("Rule", "path age keep_first age_by_file age_by_dir")


def duration(text):
    """Seconds of a tmpfiles age ("90d", "2w", "1h 30min"; a bare number is seconds)."""
    parts = _PART.findall(text)
    whole = "".join(n + u for n, u in parts) == re.sub(r"\s+", "", text)
    if not parts or not whole or any(u and u not in _UNITS for _, u in parts):
        raise ValueError(f"not an age: {text!r}")
    return sum(float(n) * _UNITS[u or "s"] for n, u in parts)


def rules(text):
    """The cleaning rules with an age in TEXT (a tmpfiles.d file); age 0 and "-" left out."""
    out = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0].startswith("#") or fields[0].rstrip("!-=~^+") not in CLEANING:
            continue
        age = fields[5]
        keep_first = age.startswith("~")
        age = age.lstrip("~")
        by = ""
        if ":" in age:
            by, age = age.split(":", 1)
        if age in ("-", "") or duration(age) == 0:
            continue
        files = "".join(c for c in by if c in "abcm") or (DEFAULT_FILE if not by else "")
        dirs = "".join(c.lower() for c in by if c in "ABCM") or (DEFAULT_DIR.lower() if not by else "")
        out.append(Rule(fields[1], duration(age), keep_first, files, dirs))
    return out


def _newest(st, letters):
    times = {"a": st.st_atime, "c": st.st_ctime, "m": st.st_mtime}
    picked = [times[c] for c in letters if c in times]
    return max(picked) if picked else None


def oldest(rule, budget=BUDGET):
    """The oldest entry under RULE's directories (its path may be a glob), by its newest
    age-by time: what the next cleanup would remove first. None when there is none, which is
    not told of a share that gives no answer: NoAnswer names it (shares.require, Look)."""
    found, look = [], shares.Look()
    seen = [0]

    def walk(path, dev, depth):
        try:
            names = cleanup.names(path)
        except OSError:
            return False
        for child in (os.path.join(path, name) for name in names):
            if seen[0] >= budget:
                return True
            seen[0] += 1
            if child in there:  # a share, unasked: another filesystem too
                continue
            try:
                st = os.lstat(child)
            except OSError:
                continue
            if st.st_dev != dev:
                continue  # another filesystem: systemd leaves it
            kept_level = rule.keep_first and depth == 0
            if stat.S_ISDIR(st.st_mode):
                busy = walk(child, dev, depth + 1)
                if not busy and not kept_level and not _has_entries(child):
                    t = _newest(st, rule.age_by_dir)
                    if t is not None:
                        found.append(t)
            elif not (st.st_mode & stat.S_ISVTX or stat.S_ISSOCK(st.st_mode)
                      or stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode) or kept_level):  # fmt: skip
                t = _newest(st, rule.age_by_file)
                if t is not None:
                    found.append(t)
        return False

    # As far as the path is written out: a pattern's directories are listed to find the rest.
    shares.require(os.path.abspath(re.split(r"[*?[]", rule.path, maxsplit=1)[0]))
    for top in matching(rule.path):
        if not look.is_dir(os.path.abspath(top)):
            continue
        try:
            dev = os.lstat(top).st_dev
        except OSError:
            continue
        there = shares.below(top)
        walk(top, dev, 0)
    return min(found) if found else None


def _has_entries(path):
    try:
        with cleanup.scandir(path) as it:
            return any(True for _ in it)
    except OSError:
        return True


def values(paths, budget=BUDGET):
    """The series for every age rule in the tmpfiles.d files PATHS, by rule path."""
    out = {}
    for path in sorted(paths):
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        for rule in rules(text):
            out[key("deepops_tmpfiles_age_seconds", path=rule.path)] = int(rule.age)
            when = oldest(rule, budget)
            if when is not None:
                out[key("tmpfiles_entries_since_seconds", path=rule.path)] = int(when)
    return out
