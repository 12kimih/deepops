"""user_path_check: the user-path suite run by itself, as an ordinary account, whenever
what it proves may have changed.

    user-path-check CONFIG.json      one look, every hour (roles/user_path_check)

A deploy, a package update and a reboot each run as root and prove nothing about what a
person's command does afterwards. Each hour this compares the host with the one of the
last run: its boot, its installed packages and what deepops recorded there. The suite
(scripts/validation/validate_user_paths.py, its local tier: no job, no load on shared
disks) runs when

- one of them changed and nothing changed further since the last look (a deploy or an
  update still under way is not judged half done);
- the last run failed: the alert speaks on the second failure in a row, so one lost
  answer is not a page;
- the last run is older than period_days.

It never runs as root: the suite refuses that, since root passes where people fail. Its
result goes to node_exporter as

    deepops_user_paths_*                          the suite's own (user_paths_record)
    deepops_user_path_failed{step}                1 for each step the last run failed
    deepops_user_path_failures                    how many runs in a row failed
    deepops_user_path_check_last_success_timestamp_seconds
                                                  the last look, whether the suite ran or not

CONFIG: suite (the suite's argv, without --json and --record), state_dir (this account's),
textfile (node_exporter's), watched (the files whose content or change tells a deploy or
an update), period_days, timeout (seconds, of one run).
Python 3.9 or newer, standard library only.
"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from . import config, proc, prom
from . import state as statefile
from .cli import run_main
from .exits import CANNOT_RUN, OK
from .files import read_textfile, write_textfile

CONFIG_KEYS = {
    "suite": list, "state_dir": str, "textfile": str, "watched": list, "period_days": (int, float),
    "timeout": int,
}  # fmt: skip
SUITE_TEXTFILE = "suite.prom"  # the suite's own metrics, in state_dir
BOOT_ID = "/proc/sys/kernel/random/boot_id"
DAY = 86400


def load_config(path):
    return config.require(path, CONFIG_KEYS)


def fingerprint(watched, boot_id=BOOT_ID):
    """What a run judged, as one digest: this boot and each of WATCHED, by its content (a
    small file) or its change time (a package database)."""
    digest = hashlib.sha256()
    for path in [boot_id, *watched]:
        digest.update(str(path).encode() + b"\0")
        try:
            size = os.stat(path).st_size
            said = Path(path).read_bytes() if size < 1 << 20 else str(os.stat(path).st_mtime_ns).encode()
        except OSError as e:
            said = type(e).__name__.encode()
        digest.update(hashlib.sha256(said).digest())
    return digest.hexdigest()


def due(state, now, seen, period_days):
    """Why the suite runs now, or "" when it does not."""
    if state.get("failures"):
        return "the last run failed"
    if state.get("ran_on") != seen:
        return "the host changed" if state.get("seen") == seen else ""
    if now - state.get("ran_at", 0) >= period_days * DAY:
        return f"the last run is {period_days:g} days old"
    return ""


def run_suite(cfg):
    """(the steps that failed, {step: why}) of one run; {"suite": why} when it gave no
    result, which is a failure of the check and said as one."""
    argv = [*cfg["suite"], "--json", "--textfile", str(Path(cfg["state_dir"]) / SUITE_TEXTFILE)]
    rc, out, err = proc.outcome(argv, timeout=cfg["timeout"])
    try:
        checks = json.loads(out)["checks"]
    except (ValueError, KeyError, TypeError):
        return {"suite": f"exit {rc}, no result: {(err or out).strip()[-300:]}"}
    return {c["name"]: c["reason"] for c in checks if c["status"] == "fail"}


def metrics(state, now, suite_text):
    values = {prom.key("deepops_user_path_failed", step=step): 1 for step in state.get("failed", {})}
    values[prom.key("deepops_user_path_failures")] = state.get("failures", 0)
    values[prom.key("deepops_user_path_check_last_success_timestamp_seconds")] = int(now)
    return suite_text + prom.render(values)


def look(cfg, now, run=run_suite, boot_id=BOOT_ID):
    """One look: the state after it, the suite run where it was due."""
    path = Path(cfg["state_dir"]) / "state.json"
    state = statefile.read(path, {})
    seen = fingerprint(cfg["watched"], boot_id)
    why = due(state, now, seen, cfg["period_days"])
    if why:
        failed = run(cfg)
        state.update(
            ran_on=seen,
            ran_at=int(now),
            failed=failed,
            failures=state.get("failures", 0) + 1 if failed else 0,
        )
        print(f"ran ({why}): " + ("; ".join(f"{k}: {v}" for k, v in failed.items()) or "every step passed"))
    state["seen"] = seen
    statefile.write(path, state)
    return state


def main(argv=None):
    args = (sys.argv if argv is None else argv)[1:]
    if len(args) != 1:
        print("usage: user-path-check CONFIG.json", file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(args[0])
        now = time.time()
        kept = look(cfg, now)
        suite = read_textfile(str(Path(cfg["state_dir"]) / SUITE_TEXTFILE))
        write_textfile(cfg["textfile"], metrics(kept, now, suite))
        return OK

    return run_main("user-path-check", body)


if __name__ == "__main__":
    sys.exit(main())
