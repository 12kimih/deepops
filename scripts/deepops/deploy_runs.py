"""The playbooks deploy.py started and did not see end well, kept until a run of them on
the same hosts does. Standard library only.

A host records what a play deployed at that play's end (roles/component_record), and a
playbook may have plays after it: one that proves what the first installed, or applies it.
Where such a later play failed, the record already said deployed, so the next deploy.py
found nothing behind and ended well over a service that did not work (cluster-bot.yml,
whose third play proves that the bot reaches its hosts, 2026-12-26). A record cannot tell
that; the run can.

A note is one file, written before the playbook starts: its cluster, playbook, hosts and
components, who runs it and the process. It goes when the run ends well; one that failed,
or whose process is gone (killed, interrupted, a reboot), is unfinished. Each run writes
its own file, replaced whole by a rename, so two administrators' runs never lose each
other's notes, and nothing needs a lock.

    note(cluster, playbook, hosts, components) -> the Note of a run about to start
    Note.failed(why)                              it ended, not well
    Note.done(hosts)                              it ended well on HOSTS: they are finished in
                                                  every earlier note of the playbook too
    unfinished(cluster) -> [{playbook, hosts, components, why, by, since}], the oldest first

Two places, as the deploy locks have (deploy_lock.py): SYSTEM_RUNS, every administrator's
on this host (roles/deploy_lock, root's, its group the administrators'), and one of the
account's own where that is missing or closed to it; what either holds is read. Not beside
the locks in /run: a note must outlive a reboot of this host, a lock must not.
"""

import datetime
import getpass
import json
import os
import socket
import sys
import tempfile
import uuid

import deploy_lock

FIELDS = {"cluster": str, "playbook": str, "hosts": list, "components": list, "by": str, "since": str}


def shared_place():
    """Where the administrators' notes would be: beside the locks where a test moved those
    (DEEPOPS_SHARED_LOCKS), so no test ever writes an operator's."""
    moved = deploy_lock.SHARED != deploy_lock.SYSTEM_SHARED
    return os.path.join(deploy_lock.SHARED, "unfinished") if moved else deploy_lock.SYSTEM_RUNS


def own_place():
    return os.path.join(deploy_lock.LOCKS, "unfinished")


def places():
    """([the directories to read, the one to write first], why the shared one is not among
    them or None)."""
    shared, why = deploy_lock.shared_dir(shared_place())
    return [p for p in (shared, own_place()) if p], why


def process(pid="self"):
    """This boot's process PID, told from a later one of the same number by its start: None
    where there is none."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            boot = f.read().strip()
        with open(f"/proc/{pid}/stat") as f:
            stat = f.read()
    except OSError:
        return None
    # proc(5): the command, in parentheses, may hold anything; starttime is field 22.
    return [boot, int(stat.split(" ", 1)[0]), int(stat.rpartition(")")[2].split()[19])]


def _under_way(note):
    """Whether the run of NOTE has not ended: it did not say so and its process is there."""
    mine = note.get("process")
    return not note.get("ended") and isinstance(mine, list) and len(mine) == 3 and process(mine[1]) == mine


def _write(path, note):
    """NOTE at PATH, whole or not at all; the directory's group writes it as its account does."""
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(note, f)
            os.fchmod(fd, 0o660 if os.stat(directory).st_mode & 0o020 else 0o600)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _read(say):
    """[(path, note)] of every place, oldest first; one that cannot be read is said."""
    found = []
    for place in places()[0]:
        try:
            names = sorted(n for n in os.listdir(place) if n.endswith(".json"))
        except FileNotFoundError:
            continue
        except OSError as e:
            say(f"the notes of unfinished runs cannot be read ({e})")
            continue
        for name in names:
            path = os.path.join(place, name)
            try:
                with open(path) as f:
                    note = json.load(f)
                if not all(isinstance(note.get(k), t) for k, t in FIELDS.items()):
                    raise ValueError("not a note of deploy.py")
            except FileNotFoundError:
                continue  # its run ended well meanwhile
            except (OSError, ValueError, AttributeError) as e:
                say(
                    f"a note of an unfinished run cannot be read ({path}: {e}): see what it was, then remove it"
                )
                continue
            found.append((path, note))
    return sorted(found, key=lambda f: f[1]["since"])


def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="microseconds")


class Note:
    def __init__(self, path, content):
        self.path, self.content = path, content

    def failed(self, why):
        self.content.update(ended=_now(), why=why)
        _write(self.path, self.content)

    def done(self, hosts, say=print):
        os.unlink(self.path)
        for path, old in _read(say):
            same = all(old[k] == self.content[k] for k in ("cluster", "playbook"))
            if not same or _under_way(old):
                continue
            left = [h for h in old["hosts"] if h not in hosts]
            if left == old["hosts"]:
                continue
            try:
                if left:
                    _write(path, {**old, "hosts": left})
                else:
                    os.unlink(path)
            except FileNotFoundError:
                pass  # another run's end took it


def note(cluster, playbook, hosts, components):
    """The Note of a run about to start, written."""
    place = places()[0][0]
    if place == own_place():
        os.makedirs(place, mode=0o700, exist_ok=True)
    content = {
        "cluster": cluster, "playbook": playbook, "hosts": list(hosts), "components": list(components),
        "by": f"{getpass.getuser()}@{socket.gethostname()}", "since": _now(), "process": process(),
    }  # fmt: skip
    made = Note(os.path.join(place, f"{uuid.uuid4()}.json"), content)
    _write(made.path, content)
    return made


def unfinished(cluster, say=print):
    """The runs of CLUSTER's playbooks that did not end well, the oldest first."""
    return [
        {**{k: n[k] for k in FIELDS}, "why": n.get("why") or "it never ended: killed or interrupted"}
        for _, n in _read(say)
        if n["cluster"] == cluster and not _under_way(n)
    ]


def noted(run, cluster, components, say=print, err=None):
    """RUN(playbook, hosts, password) -> (exit code, the hosts it ran on) with each run noted,
    COMPONENTS giving each playbook's. A note that cannot be written is said and stops no
    deploy."""
    err = err or sys.stderr

    def one(playbook, hosts, password):
        made = None
        try:
            made = note(cluster, playbook, hosts, components.get(playbook, ()))
        except OSError as e:
            print(f"this run is not noted, so one that fails is not run again by itself: {e}", file=err)
        code, reached = run(playbook, hosts, password)
        try:
            if made and code == 0:
                made.done(set(hosts) & set(reached), say)
            elif made:
                made.failed(f"exit {code}")
        except OSError as e:
            print(f"the note of this run could not be updated ({made.path}): {e}", file=err)
        return code, reached

    return one
