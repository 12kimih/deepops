"""What the cases of ct-devices share: stand-ins that answer as a case says, configs that are
wrong in every way."""

import json

ENV = {"ANSWERS": "{dir}/answers"}


def answers(**scripts):
    """The files of a run that make each stand-in (its name, "_" for "-") do what its bash
    script says; a case has ENV with them."""
    return {f"answers/{name.replace('_', '-')}": text for name, text in scripts.items()}


def by_arguments(replies, other="echo 'not json'; exit 1"):
    """A script that prints for each word list of REPLIES its text, or does as a (status,
    stdout, stderr) says; of a list of them the next at each call, the last from then on.
    OTHER for any other call."""
    lines = ['case "$*" in']
    for number, (words, reply) in enumerate(replies.items()):
        turns = reply if isinstance(reply, list) else [reply]
        body = [f"{turn}) {_said(one)}" for turn, one in enumerate(turns[:-1])]
        body = " ".join([*body, f"*) {_said(turns[-1])}"])
        count = (
            f'turn=$ANSWERS/turn-{number}; n=$(cat "$turn" 2>/dev/null || echo 0); echo $((n + 1)) >"$turn"; '
        )
        choose = f'{count}case "$n" in {body} esac;;' if len(turns) > 1 else _said(turns[0])
        lines.append(f"{quoted(words)}) {choose}")
    return "\n".join([*lines, f"*) {other};;", "esac", ""])


def _said(reply):
    status, out, err = reply if isinstance(reply, tuple) else (0, reply, "")
    body = f"printf '%s\\n' {quoted(out)}; " if out else ""
    body += f"printf '%s\\n' {quoted(err)} >&2; " if err else ""
    return f"{body}exit {status};;"


def quoted(text):
    return "'" + str(text).replace("'", "'\\''") + "'"


# Names a process gives itself: the kernel keeps 15 bytes, which end inside a Korean letter
# here, and lets anything but a newline through to status, a vertical tab among them.
NAMES = {
    "cut inside a letter": "x학습작업시작".encode()[:15],
    "that looks like another line": b"x\vUid:\t0",
    "of a separator and a line's words": "x\x1cUid:\t0\x85".encode(),
}


def config(**keys):
    return {"config.json": json.dumps(keys, ensure_ascii=False)}


def failing_writes(*names):
    """(what fails, the host's lines) for each file of NAMES, written through a temporary one
    beside it: a disk that is full at the write, and at the sync."""
    for name in names:
        for act, what in (("write", "written"), ("fsync", "synced")):
            yield f"a full disk as {name} is {what}", [f"at\t{act}\t.{name}-*\t1\terrno\t28"]


# Files no program can take for its config.
BROKEN = {
    "no JSON": "{not json",
    "empty": "",
    "a list": "[1, 2]",
    "a word": "null",
    "a trailing comma": '{"a": 1,}',
    "no UTF-8": b'{"a": "\xff\xfe"}',
    "cut in a character": '{"a": "김'.encode()[:-1],
    "a byte order mark": "﻿{}",
}


def broken_configs(add, args, good, wrong, written=("textfile",), beside=None):
    """Cases given a config that is broken or not there, lacks a key of GOOD, has one of
    another kind or one nobody knows, and each of WRONG, {name: its keys}. ADD takes a name,
    the arguments (config.json where the program takes it) and the files. WRITTEN are the
    keys that name a file the program writes: an empty one names no file at all. BESIDE are the
    keys the program needs and this leaves as they are: without them it would stop at those,
    whatever was broken."""

    def given(**keys):
        return config(**{**(beside or {}), **keys})

    for name, text in BROKEN.items():
        add(f"config {name}", args, {"config.json": text})
    add("no config", args, {})
    add("a config that is a directory", args, {"config.json/x": ""})
    for key in good:
        add(f"config without {key}", args, given(**{k: v for k, v in good.items() if k != key}))
        for value in (None, True, 3, -1.5, "x", "", [], ["x", 1], {}, {"가": None}):
            if value == "" and key in written:
                continue
            add(f"config {key} {value!r}", args, given(**{**good, key: value}))
    add("config with unknown keys", args, given(**good, zeta=1, alpha="가", _comment="x"))
    add("config with a comment", args, given(**good, _comment="x"))
    for name, keys in wrong.items():
        add(f"config {name}", args, given(**{**good, **keys}))


def probe(name, runs, end="exit 3", textfile=""):
    """A bpftrace that runs the program NAME: at its first start the prints of the first of RUNS,
    at its second those of the next. A print is (seconds past the last, its lines), or with a
    third part, a shell command done before it. Each moves the run's clock (the file now), and
    with a TEXTFILE waits until that says so, and keeps a copy of it: the program takes it away
    at its end. Then END."""
    lines = [
        'starts=$(cat starts 2>/dev/null || echo 0); echo $((starts + 1)) >starts; echo "$*" >>argv',
        "trap 'echo SIGTERM >>ended; exit 0' TERM",
        # No sleep: bash would say of one that the signal ended it, or not, as they race.
        # In short pieces: a signal that comes just before a read waits for its end.
        "exec {quiet}<> <(:); pause() { for ((i = $1; i > 0; i--)); do read -rt 0.02 -u $quiet _; done; }",
        "at() { echo $(($(cat now) + $1)) >now.new; /usr/bin/mv now.new now; }",
        # With no file to wait for, long enough for a print to be read before the clock moves on.
        f"said() {{ [ -n '{textfile}' ] || {{ pause 20; return; }}; for _ in {{1..1000}}; do case \"$(cat '{textfile}' 2>/dev/null)\" in *_success_timestamp_seconds*\" $(cat now)\"*) "
        f"/usr/bin/cp '{textfile}' \"seen-$starts-$1\"; return;; esac; pause 1; done; echo 'never written' >>seen; }}",
        'case "$starts" in',
    ]
    for start, prints in enumerate(runs):
        lines.append(f"{start})")
        for number, (seconds, said, *before) in enumerate(prints):
            lines += before
            # By bash itself: of a program that prints it would say that the signal ended it.
            text = quoted(f"{said}\n{name} end {number}")
            lines.append(f"at {seconds}; printf '%s\\n' {text}\nsaid {number}")
        lines.append(";;")
    return "\n".join([*lines, "esac", end, ""])


# How a probe's program is stopped from outside: by the service manager, whose signal the
# stand-in sends once all it printed was read.
STOPPED = "pause 15; kill -TERM $PPID; pause 1500"
