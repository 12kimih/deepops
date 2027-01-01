"""host_drift: what was changed on this host by hand, as node_exporter metrics.

    host-drift [run]  [--config PATH]   audit the host, write the metrics and the list
    host-drift show   [--config PATH]   print the last run's whole list, by kind

A hand change (a file under /etc, a conffile edit, a unit, a package a person
installed, a PAM stack edited around pam-auth-update) shows nowhere until someone
looks, and the next deploy or package run may undo or redo it (a hand edit
had kept pam_systemd off on the compute nodes; break_glass's pam-auth-update put it
back on all of them, and SSH logins left their jobs' cgroups). This runs the stale_files
audit's core (host_audit, the very module roles/stale_files reports with) on a timer
and exports what it finds:

  host_drift_items{kind,class}                 the items found, after the allow list
  host_drift_new_items{kind,class}             of them, first seen in the last new_hours
  host_drift_allowed_items{kind}               the items the allow list accepts
  host_drift_allowances_unused                 allow entries no item matched (stale)
  host_drift_allowances_expired                allow entries past their until date
  host_drift_item_info{kind,item}              1 for each item, at most info_limit a kind,
                                               the new ones first
  host_drift_new_item_timestamp_seconds{kind,item}
                                               when each new item was first seen (as many)
  host_drift_last_full_timestamp_seconds       when the slow kinds were last read
  host_drift_last_success_timestamp_seconds    when this ran

Kinds: unowned_config, unit_overrides, prompt_copies, changed_conffiles, hand_apt and
hand_dnf (a package run a person typed), pam (pam-auth-update's or authselect's files
edited by hand), apt_insecure and dnf_insecure (a setting that accepts unsigned
packages: host_audit.apt_insecure, host_audit.dnf_insecure) and unclaimed_software (what
stands in the shared software tree that no record claims, on the one host told to look) are
class "hand" (roles/prometheus host-drift.yml alerts on them); removed_packages
and orphan_modules (leftovers, cleaned by policy, not a person's change) and
deepops_unrecorded (a file a deepops role wrote that no component record claims: the
role's gap, not a hand change) are class "info". What a package owns, a staged install
lists or a component record claims is never an item. The slow kind (changed_conffiles:
dpkg --verify or rpm -Va reads every packaged file) is read every full_hours; between, each file of
the kept list is read again by itself (host_audit.still_changed), so one put back is no
item. What owns or claims an item is applied at every run, so a deploy that records a
file clears it at the next run. A conffile its own service rewrites (data_conffiles: a database a package
ships as a conffile) is no item.

Each item keeps the time it was first seen (the state file). An item there at the first
run that kept times (a first deploy, or the first run of this version) has none: it is
the standing list, never new, so a first deploy reports the whole list without calling
any of it new; one that appears later is new for new_hours (the alert that asks for a
look at once, roles/prometheus host-drift.yml), then joins the list. One a component
record claimed at the run before is not new either: the claim went, nobody changed the
file (a role put a package's file back and dropped its claim, and the kept list called
it a new hand change on every host).

CONFIG (roles/host_drift): textfile, state (the whole list, root's), config_dirs,
records (the component records fact file), manifests (staged installs), apt_history
(the directory of apt's history logs), history_days (how far back apt's and dnf's
history are read; apt_days, its name before, where a config has not been rewritten),
apt_tools (regexes of the tools' apt command lines), allowed
([{item, reason, kind?, until?}]: item a shell pattern on the item's text; reason
required: the site's; until the last day it holds, YYYY-MM-DD on the host's calendar,
after which its items report again and the entry is listed as expired), full_hours,
info_limit; optional: new_hours (24), data_conffiles (paths), dnf_tools (regexes of the
tools' dnf command lines; none), package_mark (the mark deepops' own runs carry,
roles/deepops_paths deepops_package_mark; none: no run is told by its comment),
dnf_history (dnf's history database; host_audit.DNF_HISTORY), software_dir (the shared
software tree; none: not looked at, and no count of it), software_claims (directories there
that another host's components own). Each optional key reads as
the tool did before it, so a host whose config the release before wrote runs as it did. What deepops' own roles
write or edit in place they record (roles/component_record: file, edit and dir items,
host_audit.record_claims), so it is never an item. Python 3.9 or newer, standard library
only.
"""

import argparse
import datetime
import fnmatch
import glob
import json
import os
import sys
import time

from . import config, host_audit, package_files, prom, proc
from .cli import run_main
from .exits import CannotRun
from .files import matching, read_state, write_atomic

PATH = "/etc/cluster-tools/host-drift.json"
CONFIG_KEYS = {
    "textfile": str,
    "state": str,
    "config_dirs": list,
    "records": str,
    "manifests": str,
    "apt_history": str,
    "apt_tools": list,
    "allowed": list,
    "full_hours": int,
    "info_limit": int,
}
# The special list of what deepops' own roles changed in place, before each role recorded
# it (roles/component_record edit: items and claims).
# history_days was apt_days until dnf's history was read too: one of the two is required
# (load_config); apt_days retires once every host's config names history_days.
CONFIG_OPTIONAL = {
    "new_hours": int,
    "data_conffiles": list,
    "history_days": int,
    "apt_days": int,
    "dnf_history": str,
    "dnf_tools": list,
    "package_mark": str,
    "software_dir": str,
    "software_claims": list,
}
NEW_HOURS = 24
HAND = (
    "unowned_config",
    "unit_overrides",
    "prompt_copies",
    "changed_conffiles",
    "hand_apt",
    "hand_dnf",
    "pam",
    "apt_insecure",
    "dnf_insecure",
    "unclaimed_software",
)
INFO = ("removed_packages", "orphan_modules", "deepops_unrecorded")
SLOW = ("changed_conffiles",)
DEBCONF_TIMEOUT = 60


def load_config(path):
    """The config roles/host_drift writes (cluster_tools.config), each allow entry with
    a pattern and a reason."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL)
    if "history_days" not in cfg:
        if "apt_days" not in cfg:
            raise config.ConfigError(f"{path}: history_days is missing or not an int")
        cfg["history_days"] = cfg["apt_days"]
    for entry in cfg["allowed"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("item"), str) and entry.get("reason")):
            raise config.ConfigError(
                f"{path}: allowed: each entry needs an item pattern and a reason: {entry!r}"
            )
        if set(entry) - {"item", "reason", "kind", "until"}:
            raise config.ConfigError(f"{path}: allowed: unknown keys in {entry!r}")
        if "until" in entry:
            try:
                datetime.date.fromisoformat(str(entry["until"]))
            except ValueError:
                raise config.ConfigError(f"{path}: allowed: until is a day, YYYY-MM-DD: {entry!r}") from None
        if entry.get("kind", HAND[0]) not in HAND + INFO:
            raise config.ConfigError(f"{path}: allowed: no kind {entry['kind']!r}")
    return cfg


def debconf_profiles():
    """The PAM profiles pam-auth-update records, or None where debconf has none."""
    try:
        done = proc.run(["debconf-show", "libpam-runtime"], timeout=DEBCONF_TIMEOUT, check=False,
                        capture_output=True, text=True)  # fmt: skip
    except (OSError, proc.TimeoutExpired):
        return None
    return host_audit.pam_recorded(done.stdout)


def collect(cfg, now, before):
    """({kind: [item]} of this host now, when the slow kinds were read, the slow kinds as
    they are now, what the component record claims); the slow from BEFORE (the last state)
    while it is younger than full_hours, each item read again. What owns or claims a path
    is applied at every run, the slow kinds' too."""
    files, dirs = host_audit.record_claims(cfg["records"])
    owned = {
        package_files.canonical(p)
        for p in package_files.owned_paths() | package_files.staged_paths(cfg["manifests"])
    }
    owned |= files
    raw = before.get("slow", {})
    full = now - before.get("full", 0) >= cfg["full_hours"] * 3600 or not all(k in raw for k in SLOW)
    raw = {"changed_conffiles": host_audit.changed_conffiles() if full
           else host_audit.still_changed(raw["changed_conffiles"])}  # fmt: skip
    data = {package_files.canonical(p) for p in cfg.get("data_conffiles", [])}
    found = {
        "unowned_config": host_audit.unowned_config(cfg["config_dirs"], owned, dirs),
        "unit_overrides": host_audit.unit_overrides(owned),
        "prompt_copies": host_audit.prompt_copies(),
        "changed_conffiles": [
            host_audit.labelled(p) for p in host_audit.unclaimed(raw["changed_conffiles"], files | data)
        ],
        "removed_packages": host_audit.removed_packages(),
        "orphan_modules": host_audit.orphan_modules(owned),
    }
    since = time.strftime("%Y-%m-%d", time.localtime(now - cfg["history_days"] * 86400))
    history = matching(os.path.join(glob.escape(cfg["apt_history"]), "history.log*"))
    found["hand_apt"] = host_audit.hand_apt(history, since, cfg["apt_tools"])
    found["hand_dnf"] = host_audit.hand_dnf(
        cfg.get("dnf_history", host_audit.DNF_HISTORY),
        since,
        cfg.get("dnf_tools", []),
        cfg.get("package_mark"),
    )
    found["pam"] = host_audit.pam_drift(recorded=debconf_profiles()) + host_audit.authselect_drift()
    found["apt_insecure"] = host_audit.apt_insecure()
    found["dnf_insecure"] = host_audit.dnf_insecure()
    if cfg.get("software_dir"):
        elsewhere = [path.rstrip("/") + "/" for path in cfg.get("software_claims", [])]
        found["unclaimed_software"] = host_audit.unclaimed_software(cfg["software_dir"], [*dirs, *elsewhere])
    # A file a deepops role wrote (its name or text says so) that no record claims.
    ours = []
    for kind in ("unowned_config", "unit_overrides", "changed_conffiles"):
        ours += [i[: -len(host_audit.DEEPOPS)] for i in found[kind] if i.endswith(host_audit.DEEPOPS)]
        found[kind] = [i for i in found[kind] if not i.endswith(host_audit.DEEPOPS)]
    found["deepops_unrecorded"] = sorted(ours)
    return found, (now if full else before.get("full", now)), raw, sorted(files) + sorted(dirs)


def first_seen(found, before, now):
    """{kind: {item: when first seen}} of FOUND: kept from BEFORE's for an item seen then,
    NOW for one new since; 0 for every item when BEFORE kept no times (the standing list
    at a first run, never new), for every item of a kind BEFORE did not look for (a kind
    added since: the list it finds was standing, not new), and for one a component record
    claimed then (only its claim went)."""
    known = before.get("first")
    if not isinstance(known, dict):
        return {kind: {item: 0 for item in items} for kind, items in found.items()}
    claims = before.get("claims", [])
    files, dirs = {c for c in claims if not c.endswith("/")}, tuple(c for c in claims if c.endswith("/"))

    def since(item):
        claimed = item.startswith("/") and (package_files.canonical(item) in files or item.startswith(dirs))
        return 0 if claimed else now

    return {
        kind: {item: known[kind].get(item, since(item)) for item in items}
        if isinstance(known.get(kind), dict)
        else {item: 0 for item in items}
        for kind, items in found.items()
    }


def new_items(left, first, now, hours):
    """{kind: {item: when first seen}} of LEFT's items first seen in the last HOURS."""
    out = {}
    for kind, items in left.items():
        for item in items:
            when = first.get(kind, {}).get(item, 0)
            if when and now - when < hours * 3600:
                out.setdefault(kind, {})[item] = when
    return out


def sift(found, allowed, today=""):
    """FOUND split by ALLOWED: ({kind: [item]} left, {kind: [item]} accepted, [entry of
    ALLOWED] that matched nothing, [entry] past its until day). An entry past its day
    (TODAY, YYYY-MM-DD, after its until) accepts nothing: its items are left again."""
    expired = [e for e in allowed if e.get("until") and today and str(e["until"]) < today]
    current = [e for e in allowed if e not in expired]
    left, accepted, used = {}, {}, set()
    for kind, items in found.items():
        for item in items:
            hits = [n for n, e in enumerate(current)
                    if e.get("kind", kind) == kind and fnmatch.fnmatchcase(item, e["item"])]  # fmt: skip
            used.update(hits)
            (accepted if hits else left).setdefault(kind, []).append(item)
    return left, accepted, [e for n, e in enumerate(current) if n not in used], expired


def metrics(left, accepted, unused, full, now, limit, new=None, expired=(), looked=HAND + INFO):
    """The textfile: counts of every kind LOOKED for, and at most LIMIT items a kind as info series,
    the NEW ones ({kind: {item: when first seen}}) first, each with its time beside."""
    values, new = {}, new or {}
    for kind in looked:
        items, fresh = left.get(kind, []), new.get(kind, {})
        cls = {"class": "hand" if kind in HAND else "info"}
        values[prom.key("host_drift_items", kind=kind, **cls)] = len(items)
        values[prom.key("host_drift_new_items", kind=kind, **cls)] = len(fresh)
        values[prom.key("host_drift_allowed_items", kind=kind)] = len(accepted.get(kind, []))
        for item in sorted(items, key=lambda i: i not in fresh)[:limit]:
            values[prom.key("host_drift_item_info", kind=kind, item=item)] = 1
            if item in fresh:
                values[prom.key("host_drift_new_item_timestamp_seconds", kind=kind, item=item)] = int(
                    fresh[item]
                )
    values[prom.key("host_drift_allowances_unused")] = len(unused)
    values[prom.key("host_drift_allowances_expired")] = len(expired)
    values[prom.key("host_drift_last_full_timestamp_seconds")] = int(full)
    values[prom.key("host_drift_last_success_timestamp_seconds")] = int(now)
    return prom.render(values)


def run(cfg, now=None):
    now = time.time() if now is None else now
    before = read_state(cfg["state"], "host-drift", "everything found is new", holding=True) or {}
    found, full, raw, claims = collect(cfg, now, before)
    left, accepted, unused, expired = sift(
        found, cfg["allowed"], time.strftime("%Y-%m-%d", time.localtime(now))
    )
    first = first_seen(found, before, int(now))
    new = new_items(left, first, now, cfg.get("new_hours", NEW_HOURS))
    state = {"at": int(now), "full": int(full), "kinds": found, "slow": raw, "first": first, "claims": claims, "left": left,
             "accepted": accepted, "unused": unused, "expired": expired}  # fmt: skip
    os.makedirs(os.path.dirname(cfg["state"]), exist_ok=True)  # the first tool on a host to keep state
    write_atomic(cfg["state"], json.dumps(state, indent=1, sort_keys=True) + "\n", mode=0o600)
    looked = [kind for kind in HAND + INFO if kind in found]
    write_atomic(
        cfg["textfile"],
        metrics(left, accepted, unused, full, now, cfg["info_limit"], new, expired, looked),
    )


def show(cfg, out=sys.stdout):
    state = read_state(cfg["state"], "host-drift", "nothing to show")
    if not state:
        raise CannotRun(f"{cfg['state']}: no run yet (systemctl start host-drift)")
    at = time.strftime("%Y-%m-%d %H:%M", time.localtime(state["at"]))
    print(f"host-drift, {at}", file=out)
    first = state.get("first", {})
    for kind in HAND + INFO:
        for item in state.get("left", {}).get(kind, []):
            when = first.get(kind, {}).get(item, 0)
            since = f"\tsince {time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}" if when else ""
            print(f"{kind}\t{item}{since}", file=out)
    for entry in state.get("unused", []):
        print(f"allowance_unused\t{entry['item']} ({entry['reason']})", file=out)
    for entry in state.get("expired", []):
        print(f"allowance_expired\t{entry['item']} (until {entry['until']}, {entry['reason']})", file=out)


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
