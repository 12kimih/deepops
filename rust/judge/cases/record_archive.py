"""record-archive: files and Prometheus blocks kept by age, what is kept already, and what cannot be."""

import json
import os

import world
from judge import NOW, Case, held_by_another

DAY = 86400
STAT = 'exec /usr/bin/stat "$@"\n'


OWN = (r"(?<=, PID )\d+", "N", "each run is a process of its own")
FULL = (
    r"(?<=No space left on device)(: '[^']*')?( -> '[^']*')?",
    "",
    "the Rust names the copy that found no room, the Python nothing or both names of a rename",
)


def aged(path, content, days, mode=0o644):
    """A file (or, content None, a directory) last written so many days ago."""

    def make(directory):
        whole = directory / path
        whole.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            whole.mkdir(exist_ok=True)
        else:
            whole.write_bytes(content if isinstance(content, bytes) else content.encode())
        whole.chmod(mode)
        os.utime(whole, (NOW - int(days * DAY),) * 2)

    return make


def block(name, first, last, *more, meta=None, days=50):
    """A Prometheus block whose samples are from FIRST to LAST days ago."""
    about = {
        "ulid": name,
        "minTime": (NOW - first * DAY) * 1000 + 7,
        "maxTime": (NOW - last * DAY) * 1000 + 999,
        "version": 1,
    }
    return [aged(f"data/{name}/meta.json", json.dumps(about) if meta is None else meta, days), aged(f"data/{name}/chunks/000001", b"\0\1" * 40000, days),
            aged(f"data/{name}/index", "index", days), aged(f"data/{name}/tombstones", "", days, 0o600), *more]  # fmt: skip


def into(at):
    """A link into the share there."""
    return lambda directory: (directory / "way").symlink_to(directory / at / "logs")


def gone(at):
    """What a case has whose share there has a file server that is gone. Its world is among its files:
    by them the judge knows what no node may run."""
    spec = {"dead": [f"{{dir}}/{at}"], "programs": {"stat": STAT}}
    return {"more_files": world.files(spec), "through": world.THROUGH, "env": {"JUDGE_PACE": "10"}}


def kept(path, content, days):
    """A copy that is there already."""
    import gzip

    return aged(f"archive/{path}", gzip.compress(content), days, 0o600)


def cases():
    out = []

    def add(
        name, steps=(), records=None, args=("{dir}/c.json",), config=None, more=(), more_files=None, **rest
    ):
        records = (
            {"logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 2}}
            if records is None
            else records
        )
        text = (
            json.dumps({"dir": "{dir}/archive", "records": records, **(config or {})})
            if not isinstance(config, str)
            else config
        )

        def prepare(directory):
            for step in steps:
                step(directory)

        out.append(Case(name, "record_archive", args, fakes="", files={"c.json": text, "archive/readme": "", "data/readme-young": "", **(more_files or {})}, prepare=prepare, masks=(OWN, FULL),
                        host=["?path\t/run/record-archive.lock\t{dir}/lock", *more], **rest))  # fmt: skip

    old = [
        aged("data/a.log", "a line\n" * 500, 3),
        aged("data/n1/day/b.log", b"\xff\x00" * 99, 9),
        aged("data/n1/empty", "", 5),
        aged("data/young", "x", 1),
        aged("data/edge", "x", 2),
        aged("data/edge-older", "x", 2.0001),
    ]
    blocks = {"tsdb": {"kind": "blocks", "path": "{dir}/data", "min_age_days": 31}}
    add("another run has the lock for good", [aged("data/old", "x", 9)], **held_by_another("lock", 1000))
    add("files old enough", old)
    add("blocks nobody may list", [*block("01OLD", 60, 40), lambda top: (top / "data").chmod(0)], blocks)
    add(
        "an age past any clock",
        old,
        {"logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 10**15}},
    )
    listing = (
        "/bin/sh",
        "-c",
        '"$@"; s=$?; /usr/bin/find archive -exec /usr/bin/stat -c "%A %Y %s %n" {} + | /usr/bin/sort -k4 | /usr/bin/sed "s/^\\(-[^ ]* [0-9]*\\) [0-9]*/\\1/; s/^\\(d[^ ]*\\) [0-9]* [0-9]*/\\1/"; exit $s',
        "sh",
    )
    add(
        "the times and modes of the copies",
        [*old, *block("01OLD", 60, 40)],
        {"logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 2}, **blocks},
        through=listing,
    )
    for act in (
        "rename a.log.gz",
        "write a.log.gz.partial",
        "fsync a.log.gz.partial",
        "open a.log.gz.partial",
        "rename *_01OLD.tar.gz",
    ):
        add(
            f"a full disk: {act}",
            [*old, *block("01OLD", 60, 40)],
            {"logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 2}, **blocks},
            more=[f"at\t{act.replace(' ', chr(9))}\t1\terrno\t28"],
        )
    # Whom a copy lets in while it is written.
    looked = "/usr/bin/stat -c '%a %n' archive/logs/*.partial >>modes"
    for name, before in {
        "new": [],
        "one a killed run left": [aged("archive/logs/a.log.gz.partial", "ha", 9)],
    }.items():
        add(f"a copy while it is written, {name}", [aged("data/a.log", "line\n" * 9, 9), *before], more=[f"at\twrite\ta.log.gz.partial\t1\trun\t{looked}"])  # fmt: skip
    add(
        "files kept already",
        [
            *old,
            kept("logs/a.log.gz", b"before", 3),
            kept("logs/n1/day/b.log.gz", b"before", 10),
            kept("logs/n1/empty.gz", b"newer", 4),
        ],
    )
    add(
        "names nobody expects",
        [aged(f"data/{n}", n, 9) for n in ("-rf", " ", "a\nb", "한글", "a.gz", "a.partial", "*", "😀")],
    )
    add(
        "a name no copy can have",
        [
            aged("data/a", "1", 9),
            aged("data/" + "b" * 245, "2", 9),
            aged("data/" + "c" * 251, "3", 9),
            aged("data/d" + "d" * 254, "5", 9),
            aged("data/e", "4", 9),
        ],
    )
    add(
        "seven names no copy can have",
        [aged("data/" + c * 250, "2", 9) for c in "abcdefg"] + [aged("data/z", "4", 9)],
    )
    add("a file nobody may read", [aged("data/a", "1", 9), aged("data/b", "2", 9, 0), aged("data/c", "3", 9)])
    add(
        "links and pipes",
        [
            aged("data/a", "1", 9),
            lambda d: os.symlink("a", d / "data/link"),
            lambda d: os.symlink("nowhere", d / "data/broken"),
            lambda d: os.mkfifo(d / "data/pipe"),
            lambda d: os.link(d / "data/a", d / "data/z"),
        ],
    )
    add(
        "a copy's place is a directory",
        [aged("data/a", "1", 9), aged("archive/logs/a.gz/x", "1", 9), aged("data/b", "2", 9)],
    )
    add("a half copy of before", [aged("data/a", "whole", 9), aged("archive/logs/a.gz.partial", "ha", 9)])
    add("nothing at all")
    add(
        "blocks",
        [
            *block("01OLD", 60, 40),
            *block("01YOUNG", 40, 10),
            *block("01EDGE", 60, 31),
            aged("data/wal/00000001", "wal", 90),
            aged("data/lock", "", 90),
            aged("data/chunks_head/x", "", 90),
        ],
        blocks,
    )
    add(
        "blocks kept already",
        [*block("01OLD", 60, 40), aged("archive/tsdb/2026-10-27_2026-11-16_01OLD.tar.gz", "there", 1)],
        blocks,
    )
    add(
        "blocks that do not say",
        [
            *block("00A", 60, 40, meta="{"),
            *block("00B", 60, 40, meta="{}"),
            *block("00C", 60, 40, meta='{"minTime": 1, "maxTime": 2}'),
            *block("01OLD", 60, 40),
        ],
        blocks,
    )
    add(
        "a block with odd files",
        [
            *block(
                "01OLD",
                60,
                40,
                aged("data/01OLD/chunks/한글", "x", 50),
                aged("data/01OLD/" + "d" * 120 + "/" + "e" * 120, "long", 50),
                aged("data/01OLD/chunks/" + "f" * 100, "a hundred", 50),
                aged("data/01OLD/bin", bytes(range(256)) * 9, 50, 0o751),
                lambda d: os.symlink("index", d / "data/01OLD/link"),
                lambda d: os.link(d / "data/01OLD/index", d / "data/01OLD/index2"),
            )
        ],
        blocks,
    )
    add(
        "two records",
        [*old, *block("01OLD", 60, 40)],
        {"logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 2}, **blocks},
    )
    add(
        "one record's directory is not there",
        old,
        {
            "gone": {"kind": "files", "path": "{dir}/none", "min_age_days": 2},
            "file": {"kind": "blocks", "path": "{dir}/c.json", "min_age_days": 2},
            "logs": {"kind": "files", "path": "{dir}/data", "min_age_days": 2},
        },
    )
    add("no records", old, {})
    add("the archive is not mounted", old, config={"dir": "{dir}/not-there"})
    add("the archive is a file", old, config={"dir": "{dir}/c.json"})
    far = {"kind": "files", "path": "{dir}/far/logs", "min_age_days": 2}
    near = {"kind": "files", "path": "{dir}/data", "min_age_days": 2}
    for name, records, config in (
        ("the archive's", None, {"dir": "{dir}/far/archive"}),
        ("one record's", {"far": far, "near": near}, None),
        ("a block directory's", {"far": {**far, "kind": "blocks"}, "near": near}, None),
        ("a linked record's", {"far": {**far, "path": "{dir}/way"}, "near": near}, None),
    ):
        add(f"{name} file server is gone", [*old, into("far")], records, config=config, **gone("far"))
    add(
        "a share below a record, whose file server is gone",
        [*old, into("data/n1/far")],
        **gone("data/n1/far"),
    )
    for args in ((), ("-h",), ("a", "b"), ("{dir}/none",)):
        add(f"words {' '.join(args)}", args=args)
    good = {"kind": "files", "path": "/a", "min_age_days": 1}
    for name, config in {
        "a relative archive": {"dir": "archive"}, "a kind": {"records": {"r": {**good, "kind": "other"}}}, "a relative path": {"records": {"r": {**good, "path": "a"}}}, "no days": {"records": {"r": {**good, "min_age_days": 0}}},
        "days that are a flag": {"records": {"r": {**good, "min_age_days": True}}}, "a name with a slash": {"records": {"a/b": good}}, "a key more": {"records": {"r": {**good, "more": 1}}}, "a key less": {"records": {"r": {"kind": "files"}}},
        "a record that is null": {"records": {"r": None}}, "records in a list": {"records": []}, "an unknown key": {"color": 1}, "no JSON": "{",
    }.items():  # fmt: skip
        add(f"config: {name}", config=config)
    return out


R = "record_archive"
BREAKS = [
    (R, "if st.st_mtime < before", "if st.st_mtime <= before"),
    (R, "if last < before:", "if first < before:"),
    (R, "int(copy.stat().st_mtime) >= int(file.stat().st_mtime)", "True"),
    (R, "os.utime(beside, (mtime, mtime))", "pass"),
    (R, "os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600", "os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644"),
    (R, "beside.unlink(missing_ok=True)  # a run", "pass  # a run"),
    (R, "exist_ok=True, mode=0o700", "exist_ok=True"),
    (R, "    finally:\n        beside.unlink(missing_ok=True)", "    finally:\n        pass"),
    (R, "if stat.S_ISREG(st.st_mode)", "if not stat.S_ISDIR(st.st_mode)"),
    (R, 'arcname=f"{source.name}/{name}"', "arcname=name"),
    (R, "failed.append(f\"{source}: {type(e).__name__}: {e}\")\n        return 0", "raise\n        return 0"),
    (R, "if len(failed) > FAILURES_NAMED else", "if failed else"),
    (R, "return 1 if failed else 0", "return 0"),
    (R, "            failed.append(name)\n", "            failed.append(name)\n            break\n"),
    (R, "if not shares.is_dir(root):", "if False:"),
    (R, "if not shares.is_dir(path):", "if False:"),
    # Without the question the program waits for as long as the case lets it: a break says another time.
    (R, "shares.require(str(root))", "shares.require(str(root), seconds=19)"),
    (R, "shares.require(str(path))", "shares.require(str(path), seconds=19)"),
    ("path_placement", "ANSWER_SECONDS = 20", "ANSWER_SECONDS = 21"),
    (R, "except (NoAnswer, OSError, ValueError", "except (OSError, ValueError"),
    (R, "except (config.ConfigError, NoAnswer, OSError)", "except (config.ConfigError, OSError)"),
    (R, "record[\"min_age_days\"] < 1 or", ""),
]  # fmt: skip
