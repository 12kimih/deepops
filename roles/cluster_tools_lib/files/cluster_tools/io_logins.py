"""io_logins: the login processes of one person that load a shared filesystem, measured
when the I/O rule needs it, and the largest of them ended.

    io-logins CONFIG.json serve     (as root, the service io-logins of roles/cluster_bot_access;
                                    the request in SSH_ORIGINAL_COMMAND; the part "io_logins" of
                                    the host evidence's config, roles/host_evidence)

The one request: `end UID MOUNT MEASURE FRACTION LOAD MODE`. FRACTION (above 0, at most 1)
of what UID's logins on this host do on MOUNT is to go; MEASURE is what the rule judged them
by (MEASURES) and LOAD what they did of it a second then (bytes, or operations of meta): where they do less
than STILL of that now the load went by itself and nothing is ended; MODE is the rule's (cluster_tools.enforcement), and this host's own counts
too: either on report ends nothing. The answer, JSON: {"mode", "rows": [{"pid", "comm",
"part", "done"}], "why"}: each process chosen with its part of the person's logins there,
done "ended", "would" (on report), or why it is still there; why, where none was chosen.

The usage report asks it (cluster_tools.usage_report --io, ask()) once its cancel is due
and a login on this host is among the sources to go (io_report.targets, which alone
chooses among a person's jobs and logins), over that way in, or on its own host by the
same command.
Nothing is measured before: a process is judged by what it does in the SECONDS after the
request, so one that ended by itself is never chosen, and no host
counts by process all day for a rule that seldom acts.

  disk         the mount is on a disk of this host: its processes' bytes between two
               samples against what their slice moved there (cluster_tools.login_procs)
  bytes, meta  a network or parallel filesystem, which no disk of this host is under:
               the probe of roles/fs_usage counts this person's operations by process
               (cluster_tools.fs_usage.by_process), by the rule's two measures

A process is ended only while it is a login process of that person and none of those a
session stands on (login_procs: describe, NEVER, end), the largest first until FRACTION
is gone, and never one that does less than MATERIAL of it: ending it would change
nothing. One request is served at a time, and a person whose processes on a mount were ended
is left alone there for AGAIN seconds, while the rule's own mean still holds what went: a
report's run made again, or another report host after a failover, ends no second round.
Python 3.9 or newer, standard library only.
"""

import json
import math
import os
import pwd
import sys
import time

from . import accounts, bot_serve, config, enforcement, fs_usage, login_procs
from .cli import run_main
from .files import alone, read_state, write_atomic
from .io_report import MATERIAL, OVER_MINUTES

KEYS = {"mounts": list, "mode": str, "fs_usage": str}
SERVICE, END = "io-logins", "end"
DISK, BYTES, META = MEASURES = ("disk", "bytes", "meta")
# How a row says it went, and how "why" begins where nothing could be measured.
ENDED, WOULD, UNMEASURED = "ended", "would", "not measured"
# Between the two samples of a disk's processes: what the probe takes, too.
SECONDS = fs_usage.PRINT_SECONDS
# The part of the load the rule judged that must still be there: a login whose copy ended
# meanwhile does next to nothing, and the largest process of next to nothing holds nobody.
STILL = 0.5
# Whose processes were ended on which mount, and when (gone at a boot, as they are).
STATE = "/run/io-logins/ended.json"
AGAIN = OVER_MINUTES * 60
# How long the asking host waits: the measure, bpftrace's start, and an end with its grace
# for each of a few processes.
TIMEOUT = 180
# How long a request waits for the one before it: with its own measure after that it still
# answers within TIMEOUT, so no process ends that the asking host, gone by then, tells nobody of.
WAIT = 90


def checked(cfg, path):
    """The part of the config, checked: "mounts" the rule's (io_rule_mounts), "mode" its switch
    for logins here, "fs_usage" the probe's config ("" where the host runs none)."""
    wrong = [k for k, kind in KEYS.items() if not isinstance(cfg.get(k), kind)]
    if wrong or set(cfg) != set(KEYS):
        raise config.ConfigError(f"{path}: io_logins holds {', '.join(KEYS)}")
    if not all(isinstance(m, str) and m.startswith("/") for m in cfg["mounts"]):
        raise config.ConfigError(f"{path}: io_logins.mounts must be a list of mount points")
    enforcement.mode(cfg["mode"], "io_logins.mode", path)
    return cfg


def on_disk(uid, mount, sleep=time.sleep):
    """([{key, pid, comm, part}] of UID's login processes on MOUNT, a disk's of this host,
    the largest first; the bytes a second their logins moved there)."""
    found = login_procs.devices(mount)
    if found is None:
        raise OSError(f"{mount} is on no disk of this host")
    device, disk = found
    before = login_procs.remember(
        login_procs.sample(uid, device=device), login_procs.slice_bytes(uid, disk=disk)
    )
    sleep(SECONDS)
    now, moved = login_procs.sample(uid, device=device), login_procs.slice_bytes(uid, disk=disk)
    rows = login_procs.named(now, moved, before)
    if moved is None or before["slice"] is None or any(not r["measured"] for r in rows):
        raise OSError("a figure behind the parts could not be read (/proc/PID/io or the slice's io.stat)")
    return rows, max(moved - before["slice"], 0) / SECONDS


def on_network(uid, mount, measure, probe, proc_root="/proc"):
    """The same on a network or parallel filesystem, by MEASURE; PROBE the fs-usage config.
    What a process that began meanwhile asks is counted for the one that started it and was
    there before (the probe's ancestor: a script that starts a cp for each file); one that
    ended meanwhile, or is in a job or no login's, is in the whole alone."""
    if not probe:
        raise OSError("this host runs no filesystem probe (roles/fs_usage)")
    before = login_procs.sample(uid, proc_root)
    asked = fs_usage.by_process(fs_usage.load_config(probe), uid, mount)
    whole = sum(row[measure] for row in asked.values())
    out = []
    for pid, row in asked.items():
        here = login_procs.describe(proc_root, pid) if row[measure] else None
        if (
            here
            and here["key"] in before
            and here["uid"] == here["slice_uid"] == uid
            and not here["keep"]
            and not here["ended"]
        ):
            out.append({"key": here["key"], "pid": pid, "comm": here["comm"], "part": row[measure] / whole})
    return sorted(out, key=lambda r: (-r["part"], r["pid"])), whole / SECONDS


def choose(rows, fraction):
    """The largest of ROWS until FRACTION of the whole is gone, none under MATERIAL of it."""
    out, left = [], fraction
    for row in rows:
        if left <= 0 or row["part"] < MATERIAL * fraction:
            break
        out.append(row)
        left -= row["part"]
    return out


def end(row, uid, mode):
    """End the process of ROW, and how that went. Refused unless MODE is enforce."""
    enforcement.require(mode, f"end process {row['pid']} ({row['comm']})")
    try:
        return ENDED if login_procs.end(row["key"], uid) else "still there after SIGKILL"
    except OSError as e:
        return f"not ended: {e}"


def shed(cfg, uid, mount, measure, fraction, load, mode, state=STATE):
    """Measure, choose and end (or, unless both MODE and the host's own are enforce, say
    what would end): the answer of the service, as a dict."""
    if not accounts.is_person(uid):
        raise bot_serve.Error(f"uid {uid} is no person's")
    if mount not in cfg["mounts"]:
        raise bot_serve.Error(f"{mount} is no mount the I/O rule judges here")
    mode = mode if enforcement.acts(cfg["mode"]) else cfg["mode"]
    whose = f"{uid} {mount}"
    with alone(state, SERVICE, WAIT):
        now = time.time()
        lately = {
            k: t for k, t in (read_state(state, SERVICE, holding=True) or {}).items() if now - t < AGAIN
        }
        if whose in lately:
            return {"mode": mode, "rows": [], "why": "their processes there were ended a moment ago"}
        answer = _shed(cfg, uid, mount, measure, fraction, load, mode)
        if any(r["done"] == ENDED for r in answer["rows"]):
            write_atomic(state, json.dumps({**lately, whose: now}), mode=0o600)
    return answer


def _shed(cfg, uid, mount, measure, fraction, load, mode):
    answer = {"mode": mode, "rows": [], "why": ""}
    try:
        rows, does = (
            on_disk(uid, mount) if measure == DISK else on_network(uid, mount, measure, cfg["fs_usage"])
        )
    except (OSError, config.ConfigError) as e:
        return {**answer, "why": f"{UNMEASURED}: {e}"}
    if does < STILL * load:
        return {**answer, "why": f"they do {does:.0f} a second now, not the {load:.0f} the rule judged"}
    chosen = choose(rows, fraction)
    if not chosen:
        answer["why"] = "no login process does a material part of it now"
    for row in chosen:
        done = WOULD
        if enforcement.acts(mode):
            done = end(row, uid, mode)
        answer["rows"].append(
            {"pid": row["pid"], "comm": row["comm"], "part": round(row["part"], 4), "done": done}
        )
    return answer


def parse(original):
    """(uid, mount, measure, fraction, load, mode) of a request, or bot_serve.Error."""
    _, uid, mount, measure, fraction, load, mode = bot_serve.request(original, {END: (6,)})
    try:
        uid, fraction, load = int(uid), float(fraction), float(load)
    except ValueError:
        raise bot_serve.Error(f"not a request this key may make: {original!r}") from None
    if (
        measure not in MEASURES
        or mode not in enforcement.MODES
        or not (0 < fraction <= 1 and 0 < load < math.inf)
    ):
        raise bot_serve.Error(f"not a request this key may make: {original!r}")
    return uid, mount, measure, fraction, load, mode


def ask(where, host, user, mount, measure, fraction, load, mode, timeout=TIMEOUT):
    """The answer of HOST, as WHERE ({"argv": the service's command, "hosts": {host: address},
    "key", "user", "known_hosts"}) reaches it: the command run here where its address is ""
    (this host), else over the key. OSError or ValueError with why there is none."""
    if host not in where["hosts"]:
        raise ValueError(f"{host} offers no {SERVICE}")
    address = where["hosts"][host]
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        raise ValueError(f"{user} has no account here") from None
    request = f"{END} {uid} {mount} {measure} {fraction:.4f} {load:.1f} {mode}"
    if address:
        env = None
        argv = bot_serve.client_argv(
            address, where["key"], where["user"], where["known_hosts"], f"{SERVICE} {request}"
        )
    else:
        argv, env = where["argv"], {**os.environ, "SSH_ORIGINAL_COMMAND": request}
    answer = bot_serve.record(argv, host, timeout, env=env)
    if not isinstance(answer.get("rows"), list):
        raise ValueError(f"{host} answered no processes")
    return answer


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[1] != "serve":
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2

    def serve():
        cfg = config.read(argv[0]).get(SERVICE.replace("-", "_"))
        if not cfg:
            raise bot_serve.Error("the I/O rule ends no login process on this host")
        print(json.dumps(shed(checked(cfg, argv[0]), *parse(os.environ.get("SSH_ORIGINAL_COMMAND")))))

    return run_main(SERVICE, serve)


if __name__ == "__main__":
    sys.exit(main())
