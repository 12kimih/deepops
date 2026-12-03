"""host_drift: what was changed on this host by hand, as node_exporter metrics.

    host-drift [run]  [--config PATH]   audit the host, write the metrics and the list
    host-drift show   [--config PATH]   print the last run's whole list, by kind

A hand change (a file under /etc, a conffile edit, a unit, a package a person
installed, a PAM stack edited around pam-auth-update) shows nowhere until someone
looks, and the next deploy or package run may undo or redo it (2026-12-02: a hand edit
had kept pam_systemd off on the compute nodes; break_glass's pam-auth-update put it
back on all of them, and SSH logins left their jobs' cgroups). This runs the stale_files
audit's core (host_audit, the very module roles/stale_files reports with) on a timer
and exports what it finds:

  host_drift_items{kind,class}                 the items found, after the allow list
  host_drift_allowed_items{kind}               the items the allow list accepts
  host_drift_allowances_unused                 allow entries no item matched (stale)
  host_drift_item_info{kind,item}              1 for each item, at most info_limit a kind
  host_drift_last_full_timestamp_seconds       when the slow kinds were last read
  host_drift_last_success_timestamp_seconds    when this ran

Kinds: unowned_config, unit_overrides, prompt_copies, changed_conffiles, hand_apt and
pam are class "hand" (roles/prometheus host-drift.yml alerts on them); removed_packages
and orphan_modules (leftovers, cleaned by policy, not a person's change) and
deepops_unrecorded (a file a deepops role wrote that no component record claims: the
role's gap, not a hand change) are class "info". What a package owns, a staged install
lists or a component record claims is never an item. The slow kinds (dpkg --verify,
the package list) are read every full_hours, from the state file between.

CONFIG (roles/host_drift): textfile, state (the whole list, root's), config_dirs,
records (the component records fact file), manifests (staged installs), apt_history
(the directory of apt's history logs), apt_days, apt_tools (regexes of the tools' apt
command lines), allowed ([{item, reason, kind?}]: item a shell pattern on the item's
text; reason required: the site's), known (the same shape: what deepops' own roles
change in place, roles/host_drift; never counted unused), full_hours, info_limit. Python 3.9 or newer, standard library
only.
"""

import argparse
import fnmatch
import glob
import json
import os
import sys
import time

from . import config, host_audit, package_files, prom, proc
from .cli import run_main
from .exits import CannotRun
from .files import write_atomic

PATH = "/etc/cluster-tools/host-drift.json"
CONFIG_KEYS = {
    "textfile": str,
    "state": str,
    "config_dirs": list,
    "records": str,
    "manifests": str,
    "apt_history": str,
    "apt_days": int,
    "apt_tools": list,
    "allowed": list,
    "known": list,
    "full_hours": int,
    "info_limit": int,
}
HAND = ("unowned_config", "unit_overrides", "prompt_copies", "changed_conffiles", "hand_apt", "pam")
INFO = ("removed_packages", "orphan_modules", "deepops_unrecorded")
SLOW = ("changed_conffiles", "removed_packages", "orphan_modules")
DEBCONF_TIMEOUT = 60


def load_config(path):
    """The config roles/host_drift writes (cluster_tools.config), each allow entry with
    a pattern and a reason."""
    cfg = config.require(path, CONFIG_KEYS)
    for entry in cfg["allowed"] + cfg["known"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("item"), str) and entry.get("reason")):
            raise config.ConfigError(
                f"{path}: allowed: each entry needs an item pattern and a reason: {entry!r}"
            )
        if set(entry) - {"item", "reason", "kind"}:
            raise config.ConfigError(f"{path}: allowed: unknown keys in {entry!r}")
        if entry.get("kind", HAND[0]) not in HAND + INFO:
            raise config.ConfigError(f"{path}: allowed: no kind {entry['kind']!r}")
    return cfg


def recorded(path):
    """The files (owned) and directories (claimed, as prefixes) the component records
    on this host claim (roles/component_record's fact file)."""
    try:
        with open(path) as f:
            items = json.load(f).get("items", {})
    except (OSError, ValueError):
        return set(), ()
    files = {i.split(":", 1)[1] for i in items if i.startswith("file:")}
    dirs = tuple(i.split(":", 1)[1].rstrip("/") + "/" for i in items if i.startswith("dir:"))
    return {package_files.canonical(p) for p in files}, dirs


def debconf_profiles():
    """The PAM profiles pam-auth-update records, or None where debconf has none."""
    try:
        done = proc.run(["debconf-show", "libpam-runtime"], timeout=DEBCONF_TIMEOUT, check=False,
                        capture_output=True, text=True)  # fmt: skip
    except (OSError, proc.TimeoutExpired):
        return None
    return host_audit.pam_recorded(done.stdout)


def collect(cfg, now, before):
    """{kind: [item]} of this host now; the slow kinds from BEFORE (the last state)
    while it is younger than full_hours."""
    files, dirs = recorded(cfg["records"])
    owned = {
        package_files.canonical(p)
        for p in package_files.owned_paths() | package_files.staged_paths(cfg["manifests"])
    }
    owned |= files
    full = now - before.get("full", 0) >= cfg["full_hours"] * 3600 or not all(
        k in before.get("kinds", {}) for k in SLOW
    )
    found = {
        "unowned_config": host_audit.unowned_config(cfg["config_dirs"], owned, dirs),
        "unit_overrides": host_audit.unit_overrides(owned),
        "prompt_copies": host_audit.prompt_copies(),
    }
    if full:
        found["changed_conffiles"] = [
            host_audit.labelled(p) for p in host_audit.changed_conffiles() if p not in files
        ]
        found["removed_packages"] = host_audit.removed_packages()
        found["orphan_modules"] = host_audit.orphan_modules(owned)
    else:
        found.update({k: before["kinds"][k] for k in SLOW})
    since = time.strftime("%Y-%m-%d", time.localtime(now - cfg["apt_days"] * 86400))
    history = sorted(glob.glob(os.path.join(cfg["apt_history"], "history.log*")))
    found["hand_apt"] = host_audit.hand_apt(history, since, cfg["apt_tools"])
    found["pam"] = host_audit.pam_drift(recorded=debconf_profiles())
    # A file a deepops role wrote (its name or text says so) that no record claims.
    ours = []
    for kind in ("unowned_config", "unit_overrides", "changed_conffiles"):
        ours += [i[: -len(host_audit.DEEPOPS)] for i in found[kind] if i.endswith(host_audit.DEEPOPS)]
        found[kind] = [i for i in found[kind] if not i.endswith(host_audit.DEEPOPS)]
    found["deepops_unrecorded"] = sorted(ours)
    return found, (now if full else before.get("full", now))


def sift(found, allowed, known=()):
    """FOUND split by ALLOWED and KNOWN: ({kind: [item]} left, {kind: [item]} accepted,
    [entry of ALLOWED] that matched nothing)."""
    allowed = list(allowed) + list(known)
    left, accepted, used = {}, {}, set(range(len(allowed) - len(known), len(allowed)))
    for kind, items in found.items():
        for item in items:
            hits = [n for n, e in enumerate(allowed)
                    if e.get("kind", kind) == kind and fnmatch.fnmatchcase(item, e["item"])]  # fmt: skip
            used.update(hits)
            (accepted if hits else left).setdefault(kind, []).append(item)
    return left, accepted, [e for n, e in enumerate(allowed) if n not in used]


def metrics(left, accepted, unused, full, now, limit):
    values = {}
    for kind in HAND + INFO:
        items = left.get(kind, [])
        values[prom.key("host_drift_items", kind=kind, **{"class": "hand" if kind in HAND else "info"})] = (
            len(items)
        )
        values[prom.key("host_drift_allowed_items", kind=kind)] = len(accepted.get(kind, []))
        for item in items[:limit]:
            values[prom.key("host_drift_item_info", kind=kind, item=item)] = 1
    values[prom.key("host_drift_allowances_unused")] = len(unused)
    values[prom.key("host_drift_last_full_timestamp_seconds")] = int(full)
    values[prom.key("host_drift_last_success_timestamp_seconds")] = int(now)
    return prom.render(values)


def read_state(path):
    try:
        with open(path) as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def run(cfg, now=None):
    now = time.time() if now is None else now
    before = read_state(cfg["state"])
    found, full = collect(cfg, now, before)
    left, accepted, unused = sift(found, cfg["allowed"], cfg["known"])
    state = {"at": int(now), "full": int(full), "kinds": found, "left": left, "accepted": accepted,
             "unused": unused}  # fmt: skip
    write_atomic(cfg["state"], json.dumps(state, indent=1, sort_keys=True) + "\n", mode=0o600)
    write_atomic(cfg["textfile"], metrics(left, accepted, unused, full, now, cfg["info_limit"]))


def show(cfg, out=sys.stdout):
    state = read_state(cfg["state"])
    if not state:
        raise CannotRun(f"{cfg['state']}: no run yet (systemctl start host-drift)")
    at = time.strftime("%Y-%m-%d %H:%M", time.localtime(state["at"]))
    print(f"host-drift, {at}", file=out)
    for kind in HAND + INFO:
        for item in state.get("left", {}).get(kind, []):
            print(f"{kind}\t{item}", file=out)
    for entry in state.get("unused", []):
        print(f"allowance_unused\t{entry['item']} ({entry['reason']})", file=out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="host-drift", description="What was changed on this host by hand.")
    ap.add_argument("action", nargs="?", choices=("run", "show"), default="run")
    ap.add_argument("--config", default=PATH)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)

    def body():
        cfg = load_config(args.config)
        (run if args.action == "run" else show)(cfg)

    return run_main("host-drift", body)


if __name__ == "__main__":
    sys.exit(main())
