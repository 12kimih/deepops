"""Previews side by side, and what a deploy spares by them (docs/deepops/ansible.md, Sparing what
changes nothing). Standard library only.

A change of code that changes no host puts every playbook that reads the code behind, and in
turn Ansible needs half an hour and more to find nothing to do. A preview of a playbook changes
nothing, so eight run at once. One that would do nothing on any of its hosts is not run: what its
plays record at their end is recorded for it, by the same module.

    previews(...)      the previews, eight at once, their output in the plan's order
    judged(...)        {host: why the playbook has to be run there, or ""}
    Spared             what a deploy has left without the spared ones, asked before each playbook

A host has what a playbook asks only if its preview ran to its end there, changed nothing, left
nothing unseen and says what the host's record is to say. Anything else is a real run, with its reason:

- a task the preview could not see (plugins/callback/play_told.py): a command Ansible does not
  run under --check, or a task the role leaves out. It is run once for a host and noted here;
  a command with another text is a new one, and so is a left out task with other sources;
- systemd has units to read again, which --check counts as no change;
- a preview that stopped, was rescued, or ignored a failure;
- a playbook whose last run there did not end well (deploy_runs.py): a restart that did not come
  is in no preview.

A preview is good for the deploy that made it and until something changes. No other run gets in
between: the deploy holds the run lock (deploy_lock.hold_run) from its first preview to the
recording. After a run that changed a host, or did not end well, what is spared is previewed again:
a host may be rendered from another's facts. A run that changed nothing leaves the previews good.
"""

from __future__ import annotations

import concurrent.futures
import datetime
import hashlib
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

# Previews that run at once. Each asks mostly one session at a time of a host, over the one
# connection the first run opened (ansible.cfg ControlPersist), and sshd gives a connection
# ten (sshd_config(5) MaxSessions); ssh opens another connection for one more. Sixteen took
# longer than eight, and 10 GiB in place of 6 (54 playbooks, 32 hosts, 48 CPUs, 2026-12-27).
AT_ONCE = 8
# Fewer playbooks than this are run as they are: previewed first, they would take longer.
FEW = 4
MODES = ("off", "tell", "on")
# Until previews have proven themselves on a cluster: a whole deploy says at its end what they
# would have spared, and goes by none.
MODE = "tell"
RECORD = "playbooks/utilities/record-previews.yml"
# What a play says to the record at its end (roles/component_record tasks/sources.yml), all of it
# handed on by RECORD (tasks/found.yml). A play that says a word not here is run: it would be lost.
RECORDED = {
    "path", "action", "sources", "managed", "named", "whole", "without", "record_source", "readers",
    "textfile_dir", "host", "wrote",
}  # fmt: skip
NOTES = "~/.cache/deepops/previews"
NOTED_DAYS = 180


def previews(run, runs, password, at_once=AT_ONCE, took=None, show=True):
    """What RUN(playbook, hosts, password, True, out) gives for each of RUNS, in their order,
    each one's seconds added to TOOK ([(playbook, seconds)]); its output is shown (SHOW)
    whole when its turn comes. A preview changes nothing, so none needs another's end:
    sixty-five in a row took an hour, four fifths of it waiting on a host (2026-12-26).
    The first runs alone: it opens the connections, and one that finds a refused password
    or no host ends the rest."""

    def one(playbook, hosts, _):
        out, started = io.BytesIO(), time.monotonic()
        result = run(playbook, hosts, password, True, out)
        if took is not None:
            took.append((playbook, time.monotonic() - started))
        return result, out.getvalue()

    pool = concurrent.futures.ThreadPoolExecutor(at_once)
    try:
        started = [pool.submit(one, *r) for r in runs[:1]]
        for i in range(len(runs)):
            result, output = started[i].result()
            if show:
                sys.stdout.buffer.write(output)
                sys.stdout.flush()
            yield result
            if i == 0:
                started += [pool.submit(one, *r) for r in runs[1:]]
    finally:
        pool.shutdown(cancel_futures=True)


class Said(NamedTuple):
    """What a run told (plugins/callback/play_told.py)."""

    unseen: dict  # {host: [(kind, text, "TASK: why")]}
    records: dict  # {host: [the words of each play's end]}
    end: dict | None  # {host: its recap}; None: the run never came to it

    @classmethod
    def read(cls, path):
        unseen, records, end = {}, {}, None
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            lines = []
        for one in map(json.loads, lines):
            if "end" in one:
                end = one["end"]
            elif "record" in one:
                records.setdefault(one["host"], []).append(one["record"])
            else:
                unseen.setdefault(one["host"], []).append(
                    (one["kind"], one["text"], f"{one['task']}: {one['unseen']}")
                )
        return cls(unseen, records, end)

    def moved(self):
        """Whether the run may have changed a host: it says so, stopped, or had systemd read units."""
        reloads = any(kind == "reload" for said in self.unseen.values() for kind, _, _ in said)
        return reloads or self.end is None or any(whys(recap) for recap in self.end.values())


def whys(recap):
    """Why a host's RECAP is not one of a playbook with nothing to do, or ""."""
    for word, why in (("unreachable", "could not be reached"), ("failures", "its preview stopped"),
                      ("rescued", "a failure was rescued"), ("ignored", "a failure was ignored"),
                      ("changed", "would change")):  # fmt: skip
        if recap.get(word):
            return f"{why} ({recap[word]})" if word == "changed" else why
    return ""


def key(kind, text, task, sources):
    """The note of a task that a preview cannot see, or None for what is never noted. SOURCES:
    {component: digest} of what the playbook deploys on the host."""
    if kind == "reload":
        return None
    if kind == "command":
        return text
    return hashlib.sha256(json.dumps([task, sorted(sources.items())]).encode()).hexdigest()[:16]


def judged(hosts, code, said, sources, had):
    """{host: why a playbook has to be run there, or "" where it has nothing to do} by its
    preview: its exit CODE and what it SAID. SOURCES: {host: {component: the digest it is to
    record}}; HAD: {host: the notes (key()) of what was run there before}. A host that failed or
    did not answer is named by the recap, and the others are judged by theirs: where its
    failure ended a play for them too, they say no digest at its end."""
    named = said.end and any(r.get("failures") or r.get("unreachable") for r in said.end.values())
    if said.end is None or (code and not named):
        return dict.fromkeys(hosts, f"its preview did not end well (exit {code})")
    out = {}
    for host in hosts:
        recap, asked = said.end.get(host), sources.get(host, {})
        why = "no play of it is for this host" if recap is None else whys(recap)
        for kind, text, task in () if why else said.unseen.get(host, ()):
            note = key(kind, text, task, asked)
            if note is None or note not in had.get(host, ()):
                why = task
                break
        out[host] = why or not_recorded(said.records.get(host, ()), asked)
    return out


def not_recorded(records, asked):
    """Why the words of a playbook's plays (RECORDS) are not a whole record of ASKED, or ""."""
    if odd := {w for words in records for w in words} - RECORDED:
        return f"records what is not handed on ({', '.join(sorted(odd))})"
    said = {}
    for words in records:
        said.update({n: d for part in ("sources", "managed") for n, d in (words.get(part) or {}).items()})
        said["component_record"] = words.get("record_source") or said.get("component_record")
    lacks = sorted(name for name, digest in asked.items() if not digest or said.get(name) != digest)
    if lacks or not asked:
        return f"its preview records no digest of {', '.join(lacks) or 'anything'}"
    return ""


def together(records):
    """RECORDS, what plays each record at their end, in their order, as one call for each record: a
    play after another adds to it, or says anew what a role names (component_record.py, play)."""
    out: dict = {}
    for said in records:
        one = out.setdefault(
            said["path"], {"sources": {}, "managed": {}, "named": {}, "whole": [], "without": {}}
        )
        for name in (name for name, digest in (said.get("sources") or {}).items() if digest):
            one["without"].pop(name, None)  # a later play that found the hardware has the word
            if name in (said.get("without") or {}):
                one["without"][name] = said["without"][name]
        for part in ("sources", "managed"):
            one[part].update({name: digest for name, digest in (said.get(part) or {}).items() if digest})
        whole = said.get("whole") or []
        for role in whole:
            one["named"][role] = []
        for role, names in (said.get("named") or {}).items():
            one["named"][role] = sorted({*one["named"].get(role, []), *names})
        one["whole"] = sorted({*one["whole"], *whole})
        for word in ("path", "readers", "textfile_dir", "record_source"):
            one[word] = said.get(word) or one.get(word) or ("" if word != "readers" else [])
    return list(out.values())


class Notes:
    """{host: {key(): the day}} of what a preview cannot see and was run, for a CLUSTER; this
    account's own, as another's runs are not seen from here."""

    def __init__(self, cluster, base=NOTES):
        name = hashlib.sha256(cluster.encode()).hexdigest()[:16]
        self.path = Path(base).expanduser() / f"{name}.json"
        try:
            self.had = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.had = {}

    def add(self, host, keys):
        today = datetime.date.today()
        oldest = (today - datetime.timedelta(days=NOTED_DAYS)).isoformat()
        kept = {k: day for k, day in self.had.get(host, {}).items() if day >= oldest}
        self.had[host] = {**kept, **dict.fromkeys(keys, today.isoformat())}

    def write(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, new = tempfile.mkstemp(dir=self.path.parent)
        with os.fdopen(fd, "w") as f:
            json.dump(self.had, f, sort_keys=True)
        os.replace(new, self.path)


class Tried(NamedTuple):
    whys: dict  # {host: judged()'s}
    said: Said
    seconds: float


class Spared:
    """What a deploy has left, without the playbooks that have nothing to do on any of their
    hosts; asked before each playbook (deploy.py, Turns). MODE on: these are recorded once
    nothing else is left to run; one that is no longer without anything to do by then is run
    after all. tell: all are run, and closing() says what would have been spared.

    RUN(playbook, hosts, password, check, out, told) runs one, its words in the file TOLD.
    RECORD(hosts, directory) writes the records, DIRECTORY/HOST.json; its exit code. HOLD() takes the run lock
    until the deploy ends. A playbook run in part (one host of its many) is no other than
    a whole one here: where one host has something to do, it runs on all, as it would have."""

    def __init__(self, mode, run, record, hold, notes, password="", say=print):
        self.mode, self.run, self.record, self.hold = mode, run, record, hold
        self.notes, self.password, self.say = notes, password, say
        self.at, self.moved, self.spared, self.recorded = None, False, [], []
        self.tried, self.outcomes, self.seconds, self.held = {}, {}, 0.0, False
        self.runs = 0

    def __enter__(self):
        self.own = tempfile.TemporaryDirectory(prefix="deploy-previews-")
        self.work = Path(self.own.name)
        return self

    def __exit__(self, *_):
        self.own.cleanup()

    def __call__(self, left, first, plan):
        if self.mode == "off" or any(playbook in first for playbook, _, _ in left):
            return left
        if left and self.at != plan["at"]:
            self.at, self.spared, self.tried = plan["at"], [], {}
            left = self.sift(left, plan)
        while not left and self.spared:
            if not self.moved:
                left = self.write_down()
                break
            again, self.spared = self.spared, []
            self.say(f"\n{len(again)} playbooks had nothing to do before those runs: looked at again")
            left = self.sift(again, plan)
        return left

    def sift(self, runs, plan):
        """RUNS without what is spared of them, which SELF keeps."""
        rows = {}
        unended = {r["playbook"] for r in plan["behind"] if r.get("unended")}
        for r in plan["behind"]:
            rows.setdefault(r["playbook"], {}).setdefault(r["host"], {})[r["component"]] = r["source"]
        asked = [r for r in runs if r[0] not in unended]
        if len(asked) < FEW:
            return runs
        if self.mode == "on" and not self.held:
            self.hold()
            self.held = True
        self.moved, began = False, time.monotonic()
        self.look(asked, rows)
        took = time.monotonic() - began
        self.seconds += took
        idle = [p for p, _, _ in asked if p in self.tried and not any(self.tried[p].whys.values())]
        self.say(
            f"\n{len(idle)} of {len(runs)} playbooks have nothing to do, by their previews ({took / 60:.1f} min)"
            + ("" if self.mode == "on" else ": all are run, to see")
        )
        for playbook, hosts, _ in runs:
            if playbook not in idle:
                self.say(f"  {Path(playbook).stem}: {self.why(playbook, hosts, playbook in unended)}")
        if self.mode != "on":
            return runs
        self.spared = [r for r in runs if r[0] in idle]
        return [r for r in runs if r[0] not in idle]

    def why(self, playbook, hosts, unended):
        if unended:
            return "its last run did not end well"
        if playbook not in self.tried:
            return "it was not previewed"
        found = self.tried[playbook].whys
        why = next(w for w in found.values() if w)
        on = [h for h in hosts if found.get(h)]
        return f"{why} [{len(on)} of {len(hosts)} hosts: {', '.join(on[:3])}{', ...' if len(on) > 3 else ''}]"

    def look(self, runs, rows):
        """The previews of RUNS, judged: SELF.tried."""
        took, names = (
            [],
            {playbook: self.work / f"preview-{self.runs + i}" for i, (playbook, _, _) in enumerate(runs)},
        )
        self.runs += len(runs)

        def one(playbook, hosts, password, check, out):
            return self.run(playbook, hosts, password, check, out, names[playbook])

        ran = previews(one, runs, self.password, took=took, show=False)
        for (playbook, hosts, _), (code, _) in zip(runs, ran):
            said = Said.read(names[playbook])
            self.tried[playbook] = Tried(
                judged(hosts, code, said, rows.get(playbook, {}), self.notes.had), said, dict(took)[playbook]
            )
            if code and said.end is None and len(self.tried) == 1:
                ran.close()  # no host or a refused password: the run itself says so, once
                break
        self.sources = rows

    def ran(self, playbook, hosts, password):
        """RUN for real; what it changed, and what it ran that no preview sees, is noted."""
        if not self.tried:  # nothing was previewed: a run as any other
            return self.run(playbook, hosts, password)
        told, before = self.work / f"run-{self.runs}", self.moved
        self.runs += 1
        started = time.monotonic()
        code, reached = self.run(playbook, hosts, password, False, None, told)
        said = Said.read(told)
        moved = bool(code) or said.moved()
        self.moved = self.moved or moved
        self.outcomes[playbook] = (time.monotonic() - started, moved, before)
        if not code and playbook in self.tried:
            for host in reached:
                found = self.tried[playbook].said.unseen.get(host, ())
                asked = self.sources.get(playbook, {}).get(host, {})
                keys = {key(kind, text, task, asked) for kind, text, task in found} - {None}
                if keys:
                    self.notes.add(host, keys)
            try:
                self.notes.write()
            except OSError as e:
                self.say(f"what previews cannot see is not noted, and is run again next time: {e}")
        return code, reached

    def write_down(self):
        """The spared playbooks recorded on their hosts: what is left to run after all, where that failed."""
        by_host: dict = {}
        for playbook, hosts, _ in self.spared:
            for host in hosts:
                by_host.setdefault(host, []).extend(self.tried[playbook].said.records[host])
        directory = Path(tempfile.mkdtemp(prefix="record-", dir=self.work))
        for host, records in by_host.items():
            (directory / f"{host}.json").write_text(json.dumps(together(records)))
        spared, self.spared = self.spared, []
        if code := self.record(list(by_host), directory):
            self.say(
                f"\nrecording {len(spared)} playbooks with nothing to do failed (exit {code}): they are run"
            )
            return spared
        self.recorded = [playbook for playbook, _, _ in spared]
        return []

    def closing(self):
        """The lines a deploy ends with."""
        if self.mode == "off" or not self.tried:
            return []
        minutes = f"the previews took {self.seconds / 60:.1f} min"
        if self.mode == "on":
            return [
                f"{len(self.recorded)} playbooks had nothing to do and were recorded without a run; {minutes}"
            ]
        idle = [p for p, tried in self.tried.items() if not any(tried.whys.values()) and p in self.outcomes]
        spent = sum(self.outcomes[p][0] for p in idle)
        out = [f"previews would have spared {len(idle)} of {len(self.outcomes)} playbooks and the "
               f"{spent / 60:.1f} min they ran; {minutes} (deploy.py --previews on goes by them)"]  # fmt: skip
        for playbook in idle:
            _, moved, before = self.outcomes[playbook]
            if moved:
                after = "after a run that changed something" if before else "WITH NOTHING CHANGED BEFORE IT"
                out.append(f"  {playbook} did change something, {after}")
        return out
