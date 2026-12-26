"""shared_data: the shared data space's downloads, its ledger and its budget
(roles/shared_space).

    cluster-shared-data CONFIG.json serve      (root: the cluster bot's service, the
                                                request in SSH_ORIGINAL_COMMAND)
        list                                     the ledger and the usage, as JSON
        fetch KIND NAME URL SHA256|- MAX_BYTES REQUESTER
                                                 record the entry, start its download
        remove KIND NAME                         its directory and its entry go
    cluster-shared-data CONFIG.json download KIND NAME
                                               (the writer; fetch starts it as a unit)
    cluster-shared-data CONFIG.json adopt KIND NAME SOURCE MANIFEST REQUESTER [--part]
                                               (root, an administrator) what REQUESTER
                                                already has below SOURCE, moved here; with
                                                --part, the published files it has
                                                (cluster_tools.shared_data_adopt)
    cluster-shared-data CONFIG.json verify KIND NAME
                                               (the writer; adopt starts it as a unit)
    cluster-shared-data CONFIG.json metrics    (root, a daily timer) the usage against
                                                the budget

The shared data (<root>/<kind>/<name>, kinds: datasets, models, containers) is written
by one account, the writer, and read by everyone. People ask the cluster bot for
something public (cluster_bot.data); an administrator approves; fetch checks the request
again here, records it and starts the download as a transient systemd unit running as
the writer, at a low CPU priority, so a long download outlives the
bot's request and never runs as root.

Public sources only: an https URL whose host resolves to global addresses alone (no
private, loopback or link-local network, no multicast group, and of an IPv6 address that
stands for an IPv4 one that one; every redirect is checked the same way),
and, when the site names hosts, one of them or below it. The connection goes to the
address that was checked (TLS still verifies the name), never to a second lookup that
could answer otherwise, and no proxy from the environment is used. The file is kept as it is
published (an archive stays packed: many small files on the shared filesystem slow
everyone), its sha256 checked when one was given, and it may not grow past MAX_BYTES
(what was asked, within the budget).

The ledger records each entry: who asked, from where, its size and checksum, and when it
came. Every change of it is one locked step. The listing adds when each entry was last
used ("used", which cluster_bot.data's cleanup goes by), the cleanup's mode ("cleanup",
enforce, report or off: cluster_tools.enforcement; remove refuses but on enforce) and its
clock ("clock") with whether it is known ("clock_known", "clock_how").

A read an NFS client serves from its own cache never reaches the server: nfs(5), "File
timestamp maintenance": "application reads, which normally update atime, are not
reflected to the server where a file's atime is actually maintained", so a model read
daily from the same nodes' caches looks unused by its access time. Where the hosts' open
watch runs (roles/shared_data_watch: every host that mounts the data records each open
its processes make), the clock is "watch": the newest open over all of them, from
Prometheus, known only while every one of them reports (watched). Elsewhere it is the
files' own times the way every cleanup on the cluster reads them (cluster_tools.cleanup
last_use: the latest of access, modification and change time), known where the
filesystem records reads at all (cluster_tools.cleanup clock_known reads the mount table:
never on noatime). Either way "used" is never before the files' own times nor the
entry's arrival. docs/slurm-cluster/shared-space.md.

Whose each part of the data is, is the ledger's fact: an entry is its requester's, as
long as they are one of PEOPLE (the roster's active people; none: everyone who asked).
Nobody is named by hand (one person written down for a space many
fill is told of data that is not theirs). A name under a kind that no entry records is
the site's where the config declares it (DECLARED: what another role writes there, a
model cache), else nobody's: put there by hand. Each part is exported with its size, its
owner and how it is held, and the people who answer for the budget are the active
requesters whose entries are the larger half of what people hold (ANSWERING), the
largest first: they are the ones the budget reached is told to (cluster_tools.disk_report):

  disk_quota_project_part_bytes{filesystem, project, part, user, held}
                                  part "kind/name"; held person, left (its requester
                                  left), site (declared) or none (nobody's)
  disk_quota_project_owner{filesystem, project, owner}          1 per person answering

Until the filesystem has project quotas, the usage is exported as the budget's project
(the disk quota metrics' project series, so the daily disk report and its alert show it
with a warn and a hard level):

  disk_quota_project_used_bytes{filesystem, project}
  disk_quota_project_limit_bytes{filesystem, project, kind}     warn, hard (the budget)
  shared_data_entries, shared_data_last_success_timestamp_seconds
  shared_data_clock_known       0 when the filesystem records no reads (noatime)

An adopted entry's verify ends in a unit that is collected at once, failed or not, so the
ledger is its one record; each entry is exported with it (user its requester):

  shared_data_verified_bad_files{part, user}          the files verify found differing
                                  from what was published or failing their own checks (0: clean)
  shared_data_unverified_since_seconds{part, user}    when an adopted entry that no
                                  verify finished came

Each finished entry's last use, as the bot's last listing judged it (its clock known;
the listing keeps it beside the ledger, used_file), and the time after which an entry
counts as unused (stale_days): what the administrators are told of (SharedDataUnused),
whatever the cleanup's mode:

  shared_data_last_used_timestamp_seconds{part, user}  when it was last used
  shared_data_stale_seconds                            unused this long, it is told of

The cleanup runs in the bot's round (cluster_bot.rounds shared-data, on the bot's host),
which records its own last success there, only when it did all it had to: a listing it
read is no round that removed what was due (roles/prometheus rules cluster-bot.yml).

Python 3.9 or newer, standard library only.
"""

import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager

from . import bot_serve, cleanup, config, enforcement, logins, proc, prometheus, shared_data_adopt
from .cli import run_main
from .exits import CANNOT_RUN, OK, CannotRun, NoAnswer
from .files import held as held_alone
from .files import sync_directory, write_atomic, write_textfile
from .prom import key, render

NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
ARITY = {"list": (0,), "fetch": (6,), "remove": (2,)}
CHUNK = 1 << 20
# A read that stalls this long fails the download; the unit's RuntimeMaxSec bounds it all.
READ_TIMEOUT = 120
START_TIMEOUT = 60
# An entry still "fetching" this long after it was asked for has its unit, or lost it.
STARTED_BY = 2 * START_TIMEOUT
# The bot gives up on a listing after 120 s, and the command it started would go on
# reading a disk that is already behind: it ends itself before that.
LIST_LIMIT = 100
# The longest wait for the ledger, which an adoption or a removal holds while it goes through
# its files: a request of the bot's waits no longer than a listing does.
LEDGER_WAIT = 3600
# The clock of the hosts' open watch (roles/shared_data_watch), and how long a host may go
# unheard: ten of its saves, past a restart and a missed scrape.
WATCH = "watch"
WATCH_FRESH = 600
# A download is refused on sizes older than this: the hourly metrics run stopped.
MEASURED_WITHIN = 86400
# The files looked at per entry when reading its last use: an entry is a download kept as
# published (an archive stays packed), so a few files; the bound keeps an odd one cheap.
WALK_BUDGET = 100000

CONFIG_KEYS = {
    "root": str,
    "kinds": list,
    "writer": str,
    "budget": int,
    "warn_fraction": (int, float),
    "ledger": str,
    "hosts": list,
    "command": str,
    "config": str,
    "project": str,
    "usage_metrics": bool,
    "textfile": str,
    "textfile_kept": str,
}
# people: the roster's active logins (absent or [], no roster: whoever asked is taken as
# active). declared: the "kind/name" another role of the site writes.
# cleanup: the cleanup's mode (cluster_tools.enforcement SETTINGS), enforce when absent.
# stale_days: the days without use after which an entry counts as unused (the cleanup's
# and the alert's; shared_space_data_stale_days), not exported when absent.
# watch: each host's open watch (roles/shared_data_watch), {"prometheus": URL, "hosts":
# [the hosts it runs on]}; absent or no hosts, the files' access clock.
# slice: where the downloads and checks run, deepops' services' slice (deepops_services_slice:
# docs/deepops/service-budget.md); absent, systemd's default.
CONFIG_OPTIONAL = {
    "people": list,
    "declared": list,
    "cleanup": str,
    "watch": dict,
    "slice": str,
    "stale_days": (int, float),
}
# owners: a list written by hand; the ledger says whose each entry is (2026-12-04).
# bot_service: whether the listing's stamp was exported; the bot's round records its own
# success now (2026-12-10).
CONFIG_RETIRED = {"owners": "2026-12-04", "bot_service": "2026-12-10"}
# The people who answer for the budget hold this fraction of what people hold, the
# largest first: a level passed is theirs to bring down, not a small entry's requester's.
ANSWERING = 0.5


class Error(CannotRun):
    """A request refused, or a download failed, said plainly."""


class Unanswered(NoAnswer, Error):
    """A source host did not answer: it does not resolve, or the download broke off."""


def load_config(path):
    """The config roles/shared_space writes (cluster_tools.config)."""
    cfg = config.require(path, CONFIG_KEYS, CONFIG_OPTIONAL, CONFIG_RETIRED)
    cfg.setdefault("people", None)
    cfg.setdefault("declared", [])
    cfg["cleanup"] = enforcement.mode(
        cfg.get("cleanup", enforcement.ENFORCE), "cleanup", path, enforcement.SETTINGS
    )
    if not cfg["root"].startswith("/") or not all(NAME.fullmatch(k) for k in cfg["kinds"]):
        raise config.ConfigError(f"{path}: root is an absolute path and kinds are plain names")
    if cfg["budget"] < 1 or not 0 < cfg["warn_fraction"] <= 1:
        raise config.ConfigError(f"{path}: budget is 1 or more and warn_fraction in (0, 1]")
    watch = cfg.get("watch")
    if watch and not (
        isinstance(watch.get("prometheus"), str)
        and isinstance(watch.get("hosts"), list)
        and all(isinstance(h, str) and h for h in watch["hosts"])
        and set(watch) == {"prometheus", "hosts"}
        and (watch["prometheus"] or not watch["hosts"])
    ):
        raise config.ConfigError(
            f"{path}: watch is {{prometheus: URL, hosts: [names]}}, a URL when hosts are named"
        )
    return cfg


# The IPv6 addresses a NAT64 gateway makes of IPv4 ones (RFC 6052 2.1).
NAT64 = ipaddress.ip_network("64:ff9b::/96")


def public_address(address):
    """Whether ADDRESS is one host's on the public internet. An IPv6 address that stands for
    an IPv4 one (mapped, 6to4, behind a NAT64 gateway) leads there, so that one is judged."""
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        inside = ip.ipv4_mapped or ip.sixtofour
        if ip in NAT64:
            inside = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inside is not None:
            return public_address(str(inside))
    return ip.is_global and not ip.is_multicast


def public_url(url, hosts=(), resolve=socket.getaddrinfo):
    """URL when it is a public source, else an Error (checked())."""
    checked(url, hosts, resolve)
    return url


def checked(url, hosts=(), resolve=socket.getaddrinfo):
    """(host, port, addresses) of URL when it is a public source, else an Error: https,
    no credentials in it, one of HOSTS or below one (when any are named), resolving to
    global addresses only."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port or 443
    except ValueError:  # no address in its brackets, no number for a port
        raise Error(f"not a URL: {url!r}") from None
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise Error(f"only an https URL without credentials: {url!r}")
    if hosts and not any(host == h or host.endswith("." + h) for h in hosts):
        raise Error(f"{host} is not one of the sources this cluster takes ({', '.join(hosts)})")
    try:
        found = {ai[4][0] for ai in resolve(host, port, proto=socket.IPPROTO_TCP)}
    except OSError as e:
        raise Unanswered(f"{host} does not resolve: {e}") from None
    if not found or not all(map(public_address, found)):
        raise Error(f"{host} is not a public host ({', '.join(sorted(found))})")
    return host, port, sorted(found)


def path_of(cfg, kind, name):
    if kind not in cfg["kinds"] or not NAME.fullmatch(name or ""):
        raise Error(f"not a shared data entry: {kind}/{name}")
    return os.path.join(cfg["root"], kind, name)


@contextmanager
def ledger(cfg, wait=None):
    """The ledger ({"kind/name": entry}), changed in place and written at the end, under
    one lock for the whole read, change and write; nothing is written on an error. The lock is
    the service's alone, and Unanswered after WAIT seconds (LEDGER_WAIT) without it."""
    path = cfg["ledger"]
    wait = LEDGER_WAIT if wait is None else wait
    with held_alone(path, "shared-data", wait) as holder:
        if holder:
            raise Unanswered(f"the ledger of the shared data was in use for {wait} s: {holder}")
        try:
            with open(path) as f:
                doc = json.load(f)
        except FileNotFoundError:
            doc = {}
        yield doc
        write_atomic(path, json.dumps(doc, indent=1, sort_keys=True) + "\n")


def read_ledger(cfg):
    try:
        with open(cfg["ledger"]) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def sizes(cfg):
    """{kind: {name: bytes on disk}} of the shared data, each name directly under a kind
    with everything in it: nothing followed through a link, no other filesystem
    entered. What goes while it is read is not counted."""
    out = {}
    for kind in cfg["kinds"]:
        top = os.path.join(cfg["root"], kind)
        found = out[kind] = {}

        def add(path, st, top=top, found=found):
            name = path[len(top) + 1 :].split("/", 1)[0]
            found[name] = found.get(name, 0) + st.st_blocks * 512

        try:
            dev = os.lstat(top).st_dev
        except OSError:
            continue
        for path, st in cleanup.walk(cleanup.Disk, top, dev, set(), [float("inf")], dirs=add):
            add(path, st)
    return out


def usage(cfg, found=None):
    """{kind: bytes on disk} of the shared data (FOUND: sizes read already)."""
    return {kind: sum(names.values()) for kind, names in (sizes(cfg) if found is None else found).items()}


def measured_file(cfg):
    return cfg["ledger"] + ".measured"


def used_file(cfg):
    """Where the last listing keeps each finished entry's last use, for the metrics."""
    return cfg["ledger"] + ".used"


def measured(cfg, entries, oldest=None):
    """{kind: bytes on disk} as the metrics run last measured it, with what ENTRIES (the
    ledger) says arrived since: the bot's listing never walks every file itself. Measured
    here when no run has yet. Unanswered when the figure is from before OLDEST."""
    try:
        with open(measured_file(cfg)) as f:
            doc = json.load(f)
        at, kinds = doc["at"], dict(doc["kinds"])
    except (OSError, ValueError, KeyError):
        return usage(cfg)
    if oldest is not None and at < oldest:
        raise Unanswered("the shared data was last measured too long ago (shared-data-metrics.service)")
    for e in entries.values():
        if e.get("state") == "done" and e.get("ended", 0) >= at and e["kind"] in kinds:
            kinds[e["kind"]] += e.get("bytes", 0)
    return kinds


def unit_gone(kind, name):
    """Whether systemd knows no running download of KIND/NAME; False when it does not say."""
    rc, out, _ = proc.outcome(
        ["systemctl", "show", "--property=ActiveState", "--value", f"{unit_name(kind, name)}.service"],
        timeout=20,
    )
    return rc == 0 and out.strip() in ("inactive", "failed")


def settle(cfg, now, gone=unit_gone):
    """The downloads whose unit ended without a word (a reboot, its time limit, a kill)
    marked failed and what they left removed, so the name and the budget are free again."""

    def lost(e):
        return (
            e.get("state") == "fetching"
            and now - e.get("asked", 0) > STARTED_BY
            and gone(e["kind"], e["name"])
        )

    if not any(lost(e) for e in read_ledger(cfg).values()):
        return
    with ledger(cfg) as doc:
        for e in doc.values():
            if lost(e):
                shutil.rmtree(partial_of(cfg, e["kind"], e["name"]), ignore_errors=True)
                e.update(state="failed", error="the download was stopped before its end", ended=int(now))


@contextmanager
def one_listing(cfg):
    """One listing reads the disk at a time, and none for longer than LIST_LIMIT seconds,
    its wait for another included (Unanswered)."""

    def stop(*_):
        raise Unanswered(f"no listing within {LIST_LIMIT} s: the shared data's disk is slow")

    before = signal.signal(signal.SIGALRM, stop)
    signal.alarm(LIST_LIMIT)
    try:
        with held_alone(cfg["ledger"] + ".list", "shared-data list", LIST_LIMIT) as holder:
            if holder:  # both limits end together: never on without it
                stop()
            yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def parts(cfg, found, entries):
    """Each name under a kind (FOUND, sizes) with whose it is, by the ledger (ENTRIES):
    [{part, bytes, owner, held}], held "person" (its requester, active), "left" (its
    requester is no longer one of the people), "site" (declared by the config) or "none"
    (no entry records it: nobody's)."""
    people = cfg.get("people") or None
    out = []
    for kind in sorted(found):
        for name, size in sorted(found[kind].items()):
            part = f"{kind}/{name}"
            owner = (entries.get(part) or {}).get("requester", "")
            if owner:
                held = "person" if people is None or owner in people else "left"
            else:
                held = "site" if part in cfg.get("declared", ()) else "none"
            out.append({"part": part, "bytes": size, "owner": owner, "held": held})
    return out


def answering(found_parts):
    """The people who answer for the budget: the active requesters, the largest holder
    first, until their entries are ANSWERING of what people hold; sorted."""
    held = {}
    for p in found_parts:
        if p["held"] == "person":
            held[p["owner"]] = held.get(p["owner"], 0) + p["bytes"]
    need, out = ANSWERING * sum(held.values()), []
    for owner, size in sorted(held.items(), key=lambda h: (-h[1], h[0])):
        if need <= 0:
            break
        out.append(owner)
        need -= size
    return sorted(out)


def last_used(cfg, entry):
    """When ENTRY (a ledger entry, its download done) was last used: the newest last use
    of its files (cluster_tools.cleanup), nothing followed through a link nor another
    filesystem entered; its arrival when none is later or its files are gone."""
    newest = entry.get("ended") or entry.get("asked") or 0
    where = path_of(cfg, entry["kind"], entry["name"])
    try:
        dev = os.lstat(where).st_dev
    except OSError:
        return int(newest)
    for _, st in cleanup.walk(cleanup.Disk, where, dev, set(), [WALK_BUDGET]):
        newest = max(newest, cleanup.last_use(st))
    return int(newest)


def watched(watch, now, api=None):
    """({"kind/name": when last opened}, known, how): the newest open of each entry over
    the hosts' open watches, as Prometheus has them. Known only while every host of
    WATCH["hosts"] reported within WATCH_FRESH: a host not heard from may be opening
    anything."""
    api = api or prometheus.Prometheus(watch["prometheus"])
    try:
        beats = api.query("shared_data_watch_last_success_timestamp_seconds")
        opens = api.query("max by (entry) (shared_data_watch_last_open_timestamp_seconds)")
    except prometheus.Error as e:
        return {}, False, f"Prometheus: {e}"
    heard = {}
    for r in beats:
        host = r["metric"].get("host", "")
        heard[host] = max(heard.get(host, 0.0), float(r["value"][1]))
    times = {r["metric"]["entry"]: int(float(r["value"][1])) for r in opens if r["metric"].get("entry")}
    late = [h for h in watch["hosts"] if now - heard.get(h, 0.0) > WATCH_FRESH]
    if late:
        return times, False, "no open watch heard from " + ", ".join(late)
    return times, True, f"the open watch on {len(watch['hosts'])} hosts"


def use_clock(cfg, now, clock_known=None, api=None):
    """(opens, clock, known, how): the hosts' open watch where it runs (watched), else the
    access clock where the filesystem records it (cleanup.clock_known)."""
    watch = cfg.get("watch") or {}
    if watch.get("hosts"):
        opens, known, how = watched(watch, now, api)
        return opens, WATCH, known, how
    known, how = (clock_known or cleanup.clock_known)(cfg["root"], cleanup.ACCESS)
    return {}, cleanup.ACCESS, known, how


def listing(cfg, clock_known=None, now=None, api=None):
    """The ledger, each finished entry with when it was last used ("used"), the usage
    against the budget, the cleanup's mode and whether its clock is known: the hosts'
    open watch where it runs (watched), else the access clock where the data's
    filesystem records it (CLOCK_KNOWN, cleanup.clock_known)."""
    now = time.time() if now is None else now
    opens, clock, known, how = use_clock(cfg, now, clock_known, api)
    entries = read_ledger(cfg)
    for name, entry in entries.items():
        entry.pop("uses", None)  # recorded by a button before the access times counted
        if entry.get("state") == "done":
            entry["used"] = max(last_used(cfg, entry), opens.get(name, 0))
    used = {name: e["used"] for name, e in entries.items() if "used" in e} if known else {}
    write_atomic(used_file(cfg), json.dumps({"at": int(now), "used": used}, sort_keys=True) + "\n")
    kinds = measured(cfg, entries)
    return {"entries": entries, "kinds": kinds, "used": sum(kinds.values()), "budget": cfg["budget"],
            "cleanup": cfg.get("cleanup", enforcement.ENFORCE), "clock": clock, "clock_known": known, "clock_how": how}  # fmt: skip


def unit_name(kind, name):
    return f"shared-data-{kind}-{name}"


def fetch(cfg, kind, name, url, sha256, max_bytes, requester, now, start=None, resolve=socket.getaddrinfo):
    """Record the entry and start its download (START(argv), systemd-run by default)."""
    where = path_of(cfg, kind, name)
    public_url(url, cfg["hosts"], resolve)
    if sha256 != "-" and not SHA256.fullmatch(sha256):
        raise Error("the checksum is a sha256 in hex, or -")
    if not logins.valid(requester):
        raise Error(f"not a login: {requester!r}")
    try:
        limit = int(max_bytes)
    except ValueError:
        raise Error(f"not a size in bytes: {max_bytes!r}") from None
    if limit < 1:
        raise Error("the size is 1 byte or more")
    settle(cfg, now)
    used = sum(measured(cfg, read_ledger(cfg), now - MEASURED_WITHIN).values())
    with ledger(cfg, LIST_LIMIT) as doc:
        # Downloads still running count with what they may grow to.
        coming = sum(e.get("max_bytes", 0) for e in doc.values() if e.get("state") == "fetching")
        if used + coming + limit > cfg["budget"]:
            raise Error(
                f"{limit} bytes do not fit the budget ({used} used, {coming} coming, of {cfg['budget']})"
            )
        entry = doc.get(f"{kind}/{name}")
        if (entry and entry.get("state") != "failed") or os.path.lexists(where):
            raise Error(f"{kind}/{name} exists already")
        if os.path.lexists(adopting_of(cfg, kind, name)):
            raise Error(f"{kind}/{name} is being adopted: run the same adopt again to finish it")
        doc[f"{kind}/{name}"] = {"kind": kind, "name": name, "url": url, "sha256": sha256,
                                 "max_bytes": limit, "requester": requester, "asked": int(now),
                                 "state": "fetching"}  # fmt: skip
    try:
        start_unit(cfg, "download", kind, name, "2d", start)
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        with ledger(cfg) as doc:
            doc[f"{kind}/{name}"].update(state="failed", error=f"the download did not start: {e}")
        raise Error(f"the download did not start: {e}") from None
    return {"started": unit_name(kind, name)}


def start_unit(cfg, op, kind, name, limit, start=None):
    """Start OP of KIND/NAME as a unit of its own, the writer's, in deepops' services'
    slice, for LIMIT at most (START(argv), systemd-run by default)."""
    argv = ["systemd-run", "--quiet", "--collect", f"--unit={unit_name(kind, name)}",
            *([f"--slice={cfg['slice']}"] if cfg.get("slice") else []),
            f"--uid={cfg['writer']}", f"--gid={cfg['writer']}",
            f"--property=RuntimeMaxSec={limit}",
            cfg["command"], cfg["config"], op, kind, name]  # fmt: skip
    (start or (lambda a: proc.run(a, timeout=START_TIMEOUT, capture_output=True, text=True)))(argv)


def manifest_of(cfg, kind, name):
    """Where an adopted entry's manifest is kept, beside the ledger."""
    return os.path.join(os.path.dirname(cfg["ledger"]), f"{kind}-{name}.manifest.json")


def adopt(cfg, kind, name, source, manifest, requester, now, part=False, start=None, writer=None):
    """What REQUESTER has below SOURCE of the published MANIFEST (with PART, the part of
    it SOURCE has) becomes the entry KIND/NAME (shared_data_adopt), recorded as theirs;
    its contents are then read and compared by a unit of its own (verify)."""
    where, partial = path_of(cfg, kind, name), adopting_of(cfg, kind, name)
    if not logins.valid(requester):
        raise Error(f"not a login: {requester!r}")
    if writer is None:
        account = shared_data_adopt.account_of(cfg["writer"])
        writer = (account.pw_uid, account.pw_gid)
    published = shared_data_adopt.load_manifest(manifest)
    settle(cfg, now)
    used = sum(measured(cfg, read_ledger(cfg), now - MEASURED_WITHIN).values())
    with ledger(cfg) as entries:
        entry = entries.get(f"{kind}/{name}")
        if (entry and entry.get("state") != "failed") or os.path.lexists(where):
            raise Error(f"{kind}/{name} exists already")
        doc = shared_data_adopt.survey(where, partial, source, published, requester, writer, part)
        size = sum(f["size"] for f in doc["files"].values())
        coming = sum(e.get("max_bytes", 0) for e in entries.values() if e.get("state") == "fetching")
        if used + coming + size > cfg["budget"]:
            raise Error(
                f"{size} bytes do not fit the budget ({used} used, {coming} coming, of {cfg['budget']})"
            )
        moved = shared_data_adopt.adopt(where, partial, source, doc, requester, writer)
        kept = manifest_of(cfg, kind, name)
        write_atomic(kept, json.dumps(doc) + "\n")
        entries[f"{kind}/{name}"] = {"kind": kind, "name": name, "url": doc["url"], "revision": doc["revision"],
                                     "sha256": "-", "max_bytes": size, "bytes": size, "files": moved["files"],
                                     **({"of": doc["of"]} if "of" in doc else {}),
                                     "requester": requester, "asked": int(now), "ended": int(now),
                                     "state": "done"}  # fmt: skip
    try:
        start_unit(cfg, "verify", kind, name, "7d", start)
    except (OSError, proc.CalledProcessError, proc.TimeoutExpired) as e:
        raise Error(f"{kind}/{name} is in place, and its check did not start: {e}") from None
    return {"adopted": f"{kind}/{name}", **moved, "verifying": unit_name(kind, name)}


def verify(cfg, kind, name, now=time.time, pace=None):
    """An adopted entry's files read and compared with what was published (as the writer);
    the ledger gets "verified": {"files", "bad", "unproved", "at"}. A file that differs or
    fails its own checks is an Error."""
    where, kept = path_of(cfg, kind, name), manifest_of(cfg, kind, name)
    doc = shared_data_adopt.load_manifest(kept)
    pace = pace or shared_data_adopt.pacer(shared_data_adopt.VERIFY_RATE)
    found = shared_data_adopt.verify(where, doc, kept + ".found", pace)
    with ledger(cfg) as entries:
        if f"{kind}/{name}" in entries:
            entries[f"{kind}/{name}"]["verified"] = {**found, "at": int(now())}
    if found["bad"]:
        raise Error(
            f"{kind}/{name}: {len(found['bad'])} files differ from what was published or fail their own checks: "
            f"{found['bad'][:5]}"
        )
    return {"verified": f"{kind}/{name}", "files": found["files"]}


class _Pinned(http.client.HTTPSConnection):
    """A connection to ADDRESS for the name in HOST: the address that was checked, with
    the certificate verified against the name (SNI) and the name in the Host header."""

    def __init__(self, host, address, **kwargs):
        super().__init__(host, **kwargs)
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPS(urllib.request.HTTPSHandler):
    """Every https request (redirects too) is checked, then connected to the checked
    address: the check and the connection see the same host."""

    def __init__(self, hosts, resolve, context=None):
        self.context = context or ssl.create_default_context()
        super().__init__(context=self.context)
        self.hosts, self.resolve = hosts, resolve

    def https_open(self, req):
        _, _, addresses = checked(req.full_url, self.hosts, self.resolve)
        return self.do_open(
            lambda host, **kw: _Pinned(host, addresses[0], **{**kw, "context": self.context}), req
        )


def opener_for(hosts, resolve, context=None):
    """The download's opener: pinned https, redirects checked, no proxy, no plain http."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _PinnedHTTPS(hosts, resolve, context), _Checked(hosts, resolve)
    ).open


class _Checked(urllib.request.HTTPRedirectHandler):
    """Every redirect is to a public source too."""

    def __init__(self, hosts, resolve):
        self.hosts, self.resolve = hosts, resolve

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl, self.hosts, self.resolve)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def file_name(url):
    """The file's name from the URL's last path part, safe as one name: download when none."""
    base = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    return base[:200] or "download"


def partial_of(cfg, kind, name):
    """Where a download is written until it is whole: hidden, beside its place."""
    return os.path.join(cfg["root"], kind, f".{name}.partial")


def adopting_of(cfg, kind, name):
    """Where adopt collects a person's files until all are there: not a download's
    directory, which every download begins by removing. What is in it is nowhere else."""
    return os.path.join(cfg["root"], kind, f".{name}.adopting")


def download(cfg, kind, name, now=time.time, opener=None, resolve=socket.getaddrinfo):
    """The download fetch started (as the writer): into a hidden directory beside its
    place, checked, then moved there in one rename; the ledger says how it ended."""
    where = path_of(cfg, kind, name)
    entry = read_ledger(cfg).get(f"{kind}/{name}") or {}
    if entry.get("state") != "fetching":
        raise Error(f"{kind}/{name} is not waiting for a download")
    partial = partial_of(cfg, kind, name)
    shutil.rmtree(partial, ignore_errors=True)
    os.mkdir(partial, 0o755)
    try:
        url = public_url(entry["url"], cfg["hosts"], resolve)
        open_url = opener or opener_for(cfg["hosts"], resolve)
        digest, size = hashlib.sha256(), 0
        with open_url(urllib.request.Request(url, headers={"User-Agent": "cluster-shared-data"}),
                      timeout=READ_TIMEOUT) as resp:  # fmt: skip
            target = os.path.join(partial, file_name(resp.geturl() or url))
            with open(target, "xb") as out:
                while chunk := resp.read(CHUNK):
                    size += len(chunk)
                    if size > entry["max_bytes"]:
                        raise Error(f"larger than the {entry['max_bytes']} bytes asked for")
                    digest.update(chunk)
                    out.write(chunk)
                # An early end of the connection reads as the end of the body: http.client
                # raises nothing for read(n) (cpython Lib/http/client.py, HTTPResponse.read).
                whole = (getattr(resp, "headers", None) or {}).get("Content-Length")
                if whole is not None and size != int(whole):
                    raise Unanswered(f"the download broke off at {size} of {whole} bytes")
                out.flush()
                os.fsync(out.fileno())
        if entry["sha256"] != "-" and digest.hexdigest() != entry["sha256"]:
            raise Error(f"the sha256 is {digest.hexdigest()}, not the {entry['sha256']} given")
        sync_directory(partial)
        os.rename(partial, where)
        sync_directory(os.path.dirname(where))  # before the ledger, which is synced, says so
    except (Error, OSError, ValueError, http.client.HTTPException) as e:
        shutil.rmtree(partial, ignore_errors=True)
        with ledger(cfg) as doc:
            doc[f"{kind}/{name}"].update(state="failed", error=str(e) or type(e).__name__, ended=int(now()))
        raise (Unanswered if isinstance(e, (NoAnswer, OSError, http.client.HTTPException)) else Error)(
            f"{kind}/{name}: {e}"
        ) from None
    with ledger(cfg) as doc:
        doc[f"{kind}/{name}"].update(state="done", bytes=size, sha256_got=digest.hexdigest(),
                                     file=os.path.basename(target), ended=int(now()))  # fmt: skip
    return {"done": f"{kind}/{name}", "bytes": size}


def remove(cfg, kind, name):
    """An entry's directory and its ledger line go: the cleanup's removal, refused but on
    enforce (cluster_tools.enforcement)."""
    where = path_of(cfg, kind, name)
    enforcement.require(cfg.get("cleanup", enforcement.ENFORCE), f"remove {kind}/{name}")
    with ledger(cfg) as doc:
        if os.path.islink(where):
            os.unlink(where)
        elif os.path.isdir(where):
            shutil.rmtree(where)  # entries below are unlinked, never followed
        elif os.path.lexists(where):
            os.unlink(where)
        gone = doc.pop(f"{kind}/{name}", None) is not None
        for kept in (manifest_of(cfg, kind, name), manifest_of(cfg, kind, name) + ".found"):
            if os.path.exists(kept):
                os.unlink(kept)
    return {"removed": f"{kind}/{name}", "recorded": gone}


def mount_of(path):
    path = os.path.realpath(path)
    while not os.path.ismount(path):
        path = os.path.dirname(path)
    return path


def verification(cfg, entries):
    """{key: value} of what verify found of each entry of ENTRIES (the ledger): the files
    that differ, and when an adopted one (its manifest kept) that no verify finished came."""
    out = {}
    for part, e in sorted(entries.items()):
        who = {"part": part, "user": e.get("requester", "")}
        if "verified" in e:
            out[key("shared_data_verified_bad_files", **who)] = len(e["verified"].get("bad") or ())
        elif e.get("state") == "done" and os.path.exists(manifest_of(cfg, e["kind"], e["name"])):
            out[key("shared_data_unverified_since_seconds", **who)] = int(e.get("ended") or e.get("asked", 0))
    return out


def unused(cfg, entries):
    """{key: value} of each finished entry's last use the last listing judged (used_file;
    none while its clock was unknown), and the time after which one counts as unused."""
    out = {}
    if cfg.get("stale_days") is not None:
        out[key("shared_data_stale_seconds")] = int(cfg["stale_days"] * 86400)
    try:
        with open(used_file(cfg)) as f:
            used = json.load(f)["used"]
    except (OSError, ValueError, KeyError, TypeError):
        return out
    if not isinstance(used, dict):
        return out
    for part, e in sorted(entries.items()):
        if e.get("state") == "done" and isinstance(used.get(part), (int, float)):
            out[key("shared_data_last_used_timestamp_seconds", part=part, user=e.get("requester", ""))] = int(
                used[part]
            )
    return out


def metrics(cfg, now, clock_known=None, api=None):
    entries = read_ledger(cfg)
    values = {
        key("shared_data_entries"): len(entries),
        key("shared_data_clock_known"): int(use_clock(cfg, now, clock_known, api)[2]),
        key("shared_data_last_success_timestamp_seconds"): int(now),
    }
    labels = {"filesystem": mount_of(cfg["root"]), "project": cfg["project"]}
    found = sizes(cfg)
    write_atomic(measured_file(cfg), json.dumps({"at": int(now), "kinds": usage(cfg, found)}) + "\n")
    values.update(verification(cfg, entries))
    values.update(unused(cfg, entries))
    held = parts(cfg, found, entries)
    for p in held:
        values[key("disk_quota_project_part_bytes", part=p["part"], user=p["owner"], held=p["held"],
                   **labels)] = p["bytes"]  # fmt: skip
    for owner in answering(held):
        values[key("disk_quota_project_owner", owner=owner, **labels)] = 1
    if cfg["usage_metrics"]:
        values[key("disk_quota_project_used_bytes", **labels)] = sum(usage(cfg, found).values())
        values[key("disk_quota_project_limit_bytes", kind="hard", **labels)] = cfg["budget"]
        warn = int(cfg["budget"] * cfg["warn_fraction"])
        values[key("disk_quota_project_limit_bytes", kind="warn", **labels)] = warn
    write_textfile(cfg["textfile"], render(values), cfg["textfile_kept"])


def serve(cfg, original, now):
    words = bot_serve.request(original, ARITY)
    op, args = words[0], words[1:]
    if op == "list":  # the bot's rounds and its requests
        with one_listing(cfg):
            settle(cfg, now)
            return listing(cfg)
    if op == "fetch":
        return fetch(cfg, *args, now)
    return remove(cfg, *args)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    part = argv[1:2] == ["adopt"] and argv[-1:] == ["--part"]
    argv = argv[:-1] if part else argv
    ops = {("serve", 0), ("metrics", 0), ("download", 2), ("verify", 2), ("adopt", 5)}
    if len(argv) < 2 or (argv[1], len(argv) - 2) not in ops:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return CANNOT_RUN

    def body():
        cfg = load_config(argv[0])
        if argv[1] == "serve":
            result = serve(cfg, os.environ.get("SSH_ORIGINAL_COMMAND"), time.time())
        elif argv[1] == "download":
            result = download(cfg, *argv[2:])
        elif argv[1] == "adopt":
            result = adopt(cfg, *argv[2:], time.time(), part)
        elif argv[1] == "verify":
            result = verify(cfg, *argv[2:])
        else:
            return metrics(cfg, time.time()) or OK
        print(json.dumps(result, sort_keys=True))
        return OK

    return run_main("cluster-shared-data", body)


if __name__ == "__main__":
    sys.exit(main())
