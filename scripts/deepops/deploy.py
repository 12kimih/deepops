#!/usr/bin/env python3
"""Deploy everything the hosts run from older code or config, in one command.

Playbooks picked by hand leave the rest behind, and in one `ansible-playbook a b c` a
host that fails in a takes b and c from every host. This asks the monitoring what is
behind (deepops:component_behind:info, the alerts ComponentNotDeployed and
ComponentNeverDeployed) on the host the config runs Prometheus on, through Ansible
there (any machine that deploys reaches it, whatever the cluster's firewall), after
writing there what this checkout deploys (the expected component state), orders it
as the site's deploy does, and runs each playbook by
itself on the hosts that lack it: one that fails is said at the end and stops no other.
So is one that ran on not every host it was for (no play of it is for the others).
With --previews on, what is behind is previewed first, eight at a time, and a playbook that
has nothing to do on any of its hosts is recorded as deployed there, not run
(deploy_previews.py). Until that is the default, a deploy of all that is behind says at its
end what it would have spared.
Where each host runs its own Prometheus, one that is off is said and left out, and the
rest are deployed; run it again once it is back.
Where Prometheus is not deployed yet (a new cluster), every component the deploy wants
present on the hosts it would watch is behind: the first run is the whole deploy. So is
everything on a host that answers but exports no component record (roles/os_updates not
deployed there: deepops:component_record_unreported:info), which is said, and the
playbook that starts the records (RECORDER's) then runs first. What the site holds back
(deepops_deploy_holds) is never run, and always said with its reason and what of it is not
held (Slurm's job scripts and submit policy, slurm-jobs.yml). A playbook picked
with --only brings with it the one the others refuse to run without (the cluster_tools
package's), where that one is behind on its hosts. A node image that is behind (a
Warewulf cluster: deepops:image_component_behind:info, the alert NodeImageBehind) is always
said and never built with the rest: the next node to reboot boots what was built, a new
kernel or driver in it too, so when is a person's decision. --images builds those and
deploys nothing else. A playbook whose last run here did not end well (it failed, or was
killed or interrupted) is run again on the hosts of that run, whatever the monitoring says,
until one ends well: a host records a play's deploy at the play's end, before a later play
of the playbook proves or applies it (scripts/deepops/deploy_runs.py).

A wide deploy runs an hour, and newer commits reach the origin meanwhile. Between two
playbooks it lets the checkouts go, so a sync that waits for them (sync.py --wait) moves
them there; while a playbook runs they stand still. Where they moved, the next playbook is
not taken from the old plan: what is behind is asked again (by the moved checkout's own
deploy.py), said in one line, and the deploy goes on with that. What this run has already
run on a host is not run there again for the same source, whether it ended well or not;
one the move put behind again, or mended, is. --stop ends the running deploy of this
account after the playbook it is in. With --check each run is a preview
(ansible-playbook --check --diff), several at a time: nothing on a host changes. The sudo password
is asked once and handed to each run on its standard input, never in a file or an
argument; left empty, the runs give sudo none (hosts whose sudo asks for none). Without a
terminal (a pipe, a scheduler) it is the first line of standard input, and none there is
empty.

Usage (from the deepops directory, as yourself):
  uv run scripts/deepops/deploy.py --list            # what is behind, and where
  uv run scripts/deepops/deploy.py --check           # what deploying it would change
  uv run scripts/deepops/deploy.py -l gpu5           # a first host
  uv run scripts/deepops/deploy.py                   # every host
  uv run scripts/deepops/deploy.py --skip grafana,nfs-server
  uv run scripts/deepops/deploy.py --only nhc,coredump
  uv run scripts/deepops/deploy.py --images          # the node images behind (on the Warewulf server)
  uv run scripts/deepops/deploy.py --stop            # end the running one after its playbook
"""

import argparse
import base64
import contextlib
import datetime
import difflib
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import component_playbooks  # noqa: E402
import deploy_lock  # noqa: E402
import deploy_previews  # noqa: E402
import deploy_runs  # noqa: E402
import deploy_stop  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402
import sync  # noqa: E402
import yaml_load  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
BEHIND = "deepops:component_behind:info"
UNPORTED = "deepops:component_unported:info"
IMAGES = "count by (image, component) (deepops:image_component_behind:info)"
# The playbook that builds every node image, and the limit that reaches it (its header).
IMAGE_PLAYBOOK = "playbooks/provisioning/warewulf-image.yml"
IMAGE_LIMIT = "warewulf-server,warewulf-node,warewulf-image"
UNREPORTED = "deepops:component_record_unreported:info"
RULES = ROOT / "roles/prometheus/files/rules"
# The component whose deploy exports every component record to the monitoring
# (roles/os_updates, os-updates-metrics): until it runs on a host, nothing there can be
# compared, and a host none of whose components were judged was read as converged.
RECORDER = "os_updates"
# ansible-playbook's exit code for an unreachable host, and plugins/callback/become_check's
# for a refused sudo password.
UNREACHABLE = 4


def order(root=ROOT, behind=(), records_first=False):
    """The playbooks in the order to run them: those the rest refuse to run without, then
    the site deploy's imports, each at its first place. The site's deploy is its kind's
    (repo_files.KINDS): the one that imports the most of the playbooks BEHIND. With
    RECORDS_FIRST (a host exports no component record yet) RECORDER's playbook comes
    right after the first: a later failure leaves the records started."""
    imports = {d: repo_files.imports(lambda rel: (root / rel).read_text(), d) for d in repo_files.DEPLOYS}
    site = max(imports, key=lambda d: len(set(imports[d]) & set(behind)))  # ties: the first, Slurm's
    first = component_playbooks.movers(root)[:1]
    if records_first:
        first += [component_playbooks.playbooks(root)[RECORDER]]
    return list(dict.fromkeys(first + imports[site]))


def plan(samples, ranks, limit=(), only=(), skip=(), first=(), hosts=()):
    """([(playbook, its hosts behind, their components)] in RANKS' order, a playbook it
    does not hold last; the components behind that name no playbook). SAMPLES: the
    metric's label sets. LIMIT: these hosts alone; ONLY, SKIP: playbook names (nhc).
    HOSTS: the order every list has the hosts in. FIRST: the playbooks the others refuse to run without; ONLY keeps those too, on the
    hosts its own playbooks go to (2026-12-23: a roster edit alone was refused, the
    package behind since the last sync)."""
    found, rest = {}, set()
    for s in samples:
        if limit and s["host"] not in limit:
            continue
        playbook = s.get("playbook") or ""
        if not playbook:
            rest.add(s["component"])
            continue
        name = Path(playbook).stem
        if name in skip or only and name not in only and playbook not in first:
            continue
        on, components = found.setdefault(playbook, (set(), set()))
        on.add(s["host"])
        components.add(s["component"])
    if only:
        reached = {h for p, (on, _) in found.items() if Path(p).stem in only for h in on}
        for playbook in [p for p in found if Path(p).stem not in only]:
            found[playbook][0].intersection_update(reached)
            if not found[playbook][0]:
                del found[playbook]
    place = {p: i for i, p in enumerate(ranks)}
    runs = sorted(found, key=lambda p: (place.get(p, len(place)), p))

    def listed(p):
        return sorted(found[p][0], key=lambda h: settings.order_key(h, hosts)), sorted(found[p][1])

    return [(p, *listed(p)) for p in runs], sorted(rest)


# The playbook that applies the roster imports whole playbooks, for their people's share.
TAGS = {"playbooks/roster.yml": "people"}


def named_hosts(playbook):
    """Whether PLAYBOOK is one play whose hosts the caller names (-e hostlist=, its
    default a group): it may have been run on a host outside that group, and only
    hostlist reaches that host again. A playbook of several plays is never given it:
    each play's hosts would become the same."""
    try:
        plays = yaml_load.load((ROOT / playbook).read_text()) or []
    except OSError:
        return False
    return len(plays) == 1 and "hostlist" in str(plays[0].get("hosts", ""))


def command(playbook, hosts, check=False):
    """The arguments that deploy PLAYBOOK to HOSTS; with CHECK, that preview it."""
    tags = ["--tags", TAGS[playbook]] if playbook in TAGS else []
    named = ["-e", "hostlist=" + ",".join(hosts)] if named_hosts(playbook) else []
    preview = ["--check", "--diff"] if check else []
    return ["-l", ",".join(hosts), *named, playbook, *tags, *preview]


# A host's line in the PLAY RECAP, its colour codes taken out.
RECAP = re.compile(r"^(\S+)\s+: ok=\d+")
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


# How long a run of this tool waits for another's to end: two people deploying at once take
# turns, playbook by playbook, where the second was refused and the rest left out.
RUN_WAIT = 4 * 3600


def environment(**more):
    return {"DEEPOPS_RUN_WAIT": str(RUN_WAIT), **os.environ, **more}


# A preview gives way to what else this machine does: it may be a cluster's own controller.
NICE = ["nice", "-n", "10"]


def run(playbook, hosts, password, check=False, out=None, told=None):
    """Run PLAYBOOK on HOSTS (CHECK: a preview): ansible_playbook(). TOLD: the file it says there
    what a recap does not (plugins/callback/play_told.py), a preview its words for the record too."""
    words = command(playbook, hosts, check)
    if check and told:
        words += ["-e", json.dumps({"component_record_previewed": True})]
    return ansible_playbook(words, password, out, NICE if check else (), told)


def ansible_playbook(words, password, out=None, under=(), told=None):
    """Run ansible-playbook with WORDS (UNDER a command), its output passed on as it comes, or
    kept in OUT (a binary file): (exit code, the hosts its PLAY RECAP names, that is the hosts
    some play of it ran on)."""
    tool = shutil.which("ansible-playbook", path=str(Path(sys.executable).parent)) or "ansible-playbook"
    argv = [*under, tool, *words]
    if password:  # ansible-playbook refuses an empty password file
        argv[len(under) + 1 : len(under) + 1] = ["--become-password-file", "-"]  # -: standard input
    env = environment(
        **({"ANSIBLE_FORCE_COLOR": "1"} if sys.stdout.isatty() else {}),
        **({"DEEPOPS_TOLD": str(told)} if told else {}),
    )
    reached = set()
    with subprocess.Popen(
        argv, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as p:
        p.stdin.write(password.encode() + b"\n" if password else b"")
        p.stdin.close()
        for line in p.stdout:
            (out or sys.stdout.buffer).write(line)
            sys.stdout.flush()
            if m := RECAP.match(COLOUR.sub("", line.decode(errors="replace"))):
                reached.add(m.group(1))
    return p.returncode, reached


def image_command(password):
    """The arguments that build the node images: the playbook as root (it reaches an image
    by chroot, docs/slurm-cluster/warewulf.md), leaving nothing of root's in the checkout."""
    tool = str(Path(sys.executable).with_name("ansible-playbook"))
    return [
        "sudo", *(["-S", "-p", ""] if password else ["-n"]),
        "env", f"PATH={os.environ.get('PATH', '')}", "PYTHONDONTWRITEBYTECODE=1",
        tool, "-l", IMAGE_LIMIT, IMAGE_PLAYBOOK,
    ]  # fmt: skip


def build_images(password, call=subprocess.run):
    """Build the node images, the output passed on; the exit code. sudo reads the password
    from standard input, never from an argument or a file."""
    return call(
        image_command(password), cwd=ROOT, input=password.encode() + b"\n" if password else b""
    ).returncode


def run_again(notes, playbooks, holds, unported):
    """What NOTES (deploy_runs.unfinished) leave to run again: the label sets of BEHIND for
    them, and a line on each. PLAYBOOKS, HOLDS: component_expected.State's; UNPORTED:
    monitoring()'s. A host the playbook is no longer for (taken out of the inventory, its
    component gone, or its platform one the playbook is not ported to) drops out,
    and a playbook that deploys what the site holds back is said and left."""
    samples, said = [], []
    for n in notes:
        rows = {h: playbooks.get(h, {}) for h in n["hosts"]}
        hosts = [
            h for h, row in rows.items()
            if n["playbook"] in row.values() and any(h not in unported.get(c, ()) for c in n["components"])
        ]  # fmt: skip
        if not hosts:
            continue
        held = {c for h in hosts for c, p in rows[h].items() if p == n["playbook"] and c in holds.get(h, {})}
        said.append(
            f"{n['playbook']}: its last run on {', '.join(hosts)} did not end well ({n['why']}; {n['by']},"
            f" {n['since'][:16]})" + (f": held back by the site ({', '.join(sorted(held))})" if held else "")
        )
        if not held:
            samples += [{"host": h, "component": c, "playbook": n["playbook"]}
                        for h in hosts for c in n["components"]]  # fmt: skip
    return samples, said


def left_out(unported, order=()):
    """[(hosts, components)] of UNPORTED ({component: [host]}), one for the hosts alike, in
    the ORDER every list has them."""
    rows = {}
    for component, hosts in sorted(unported.items()):
        rows.setdefault(", ".join(sorted(set(hosts), key=lambda h: settings.order_key(h, order))), []).append(
            component
        )
    return [(hosts, ", ".join(components)) for hosts, components in sorted(rows.items())]


def images_behind(samples):
    """{image: [its components behind]} from the label sets of IMAGES."""
    out = {}
    for s in samples:
        out.setdefault(s["image"], set()).add(s["component"])
    return {image: sorted(components) for image, components in sorted(out.items())}


class Ended(Exception):
    """This deploy ends before its next playbook; str() says why."""


class Outcome(NamedTuple):
    failed: list  # [(playbook, exit code or why)]: what failed, then what was not run
    took: list  # [(playbook, seconds)] of each run, in their order
    left: list  # the playbooks not run


def deploy(runs, password, first=(), run=run, say=print, turn=None):
    """Run each of RUNS: the Outcome. TURN(left, first) is asked before each what is left to
    run now, and which the others refuse to run without (Turns); it ends the deploy by
    Ended. A refused
    password or an unreachable cluster at the very start, or a failure of one of FIRST
    (which the others refuse to run without), ends it: the rest is returned as not run. A
    run that ends well and reached not every host it was for failed too: no play of it is
    for the hosts it left out (a one-play playbook is given them as hostlist: command),
    and they stay behind. One that failed and, after the checkouts moved, ran again on the
    same hosts and ended well has not failed."""
    failed, took, left, done = {}, [], list(runs), 0
    while left or turn:  # a turn may still have something once nothing is left
        if turn:
            try:
                left, first = turn(left, first)
            except Ended as why:
                say(f"\n{why}", flush=True)
                break
            if not left:
                break
        playbook, hosts, _ = left.pop(0)
        say(f"\n== {len(took) + 1}/{len(took) + 1 + len(left)} {playbook} ({', '.join(hosts)})", flush=True)
        started = time.monotonic()
        code, reached = run(playbook, hosts, password)
        took.append((playbook, time.monotonic() - started))
        missed = [h for h in hosts if h not in reached]
        if code == 0 and not missed:
            done += 1
            if playbook in failed and failed[playbook][1] <= set(hosts):
                del failed[playbook]
            continue
        failed[playbook] = (
            f"no play ran on {', '.join(missed)}" if code == 0 else f"exit {code}",
            set(hosts),
        )
        if code and (playbook in first or (code == UNREACHABLE and not done)):
            break
    rest = [playbook for playbook, _, _ in left if playbook not in failed]
    said = [(playbook, why) for playbook, (why, _) in failed.items()]
    return Outcome(said + [(p, "not run") for p in rest], took, rest)


class Checkouts:
    """The checkouts a deploy reads (this clone and its config), held shared as a run holds
    them (deploy_lock.py): no sync moves them under a plan or a playbook."""

    # A sync's moves take seconds; past this one hangs, and nothing may run on half of it.
    WAIT = 600

    def __init__(self, root=ROOT, config=CONFIG, say=print):
        self.repos = list(dict.fromkeys(c for c in map(deploy_lock.checkout_of, (root, config)) if c))
        self.say, self.held = say, []

    def __enter__(self):
        self.hold()
        return self

    def __exit__(self, *_):
        self.release()

    def hold(self):
        try:
            self.held, moving = deploy_lock.share_checkouts(self.repos, wait=self.WAIT, say=self.say)
        except OSError as e:  # the runs say what they make of it themselves (run_lock.py)
            self.say(f"the checkouts are not held still, a sync may move them under this deploy: {e}")
            return
        if moving:
            raise Ended(f"the checkouts are still being moved ({'; '.join(moving)})")

    def release(self):
        while self.held:
            os.close(self.held.pop())

    close = release

    def turn(self):
        """Let a sync that waits move them, then hold them again."""
        deploy_lock.give_way(self.held, self.repos)
        self.hold()

    def at(self):
        """{checkout: the commit it is at}."""
        return {r: sync.git(Path(r), "rev-parse", "HEAD").stdout.strip() for r in self.repos}


class RunLock:
    """The run lock of CLUSTER, held by this deploy itself from its first preview to its end
    (deploy_lock.hold_run): what a preview found stays so. Its own runs are let through."""

    def __init__(self, cluster, say=print):
        self.cluster, self.say, self.held = cluster, say, []

    def hold(self):
        now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        holder = f"{getpass.getuser()}, pid {os.getpid()}, since {now}, from {ROOT}: {' '.join(sys.argv)}"
        named = self.cluster if deploy_lock.SYSTEM_ID.fullmatch(self.cluster) else ""
        held, by = deploy_lock.hold_run([str(CONFIG / "inventory")], named, holder, RUN_WAIT, self.say)
        if by:
            raise Ended(f"another run is still under way ({by})")
        self.held = held
        os.environ[deploy_lock.HOLDER] = holder

    def close(self):
        os.environ.pop(deploy_lock.HOLDER, None)
        while self.held:
            os.close(self.held.pop())


def recording(password):
    """RECORD of deploy_previews.Spared: the records in a directory written on their hosts."""

    def record(hosts, directory):
        words = [
            "-l",
            ",".join(hosts),
            "-e",
            json.dumps({"hostlist": ",".join(hosts), "record_dir": str(directory)}),
        ]
        return ansible_playbook([*words, deploy_previews.RECORD], password)[0]

    return record


class Unplanned(Exception):
    """What is behind could not be asked again; str() says why."""


class Turns:
    """What a deploy has left to run, asked before each playbook (deploy()'s TURN). Where the
    CHECKOUTS moved since its PLAN (gathered()), the plan is made again (REPLAN) and what this
    run already ran is left out of it: on a host, a playbook whose components there are asked
    for with the source it was run with. The monitoring alone cannot say so: a record just
    written reaches it at the next scrape, and one that failed stays behind for good. LISTED
    (deploy_stop.py) says when to end; COMPONENTS ({playbook: names}, deploy_runs.noted's) is
    kept with the plan. SPARED (deploy_previews.py) leaves out what has nothing to do."""

    # After a plan that could not be made again, the old one goes on this many seconds before
    # the next try: each asks every host, and may take minutes.
    AGAIN = 600

    def __init__(
        self, checkouts, plan, replan, listed, components, say=print, clock=time.monotonic, spared=None
    ):
        self.checkouts, self.plan, self.replan, self.listed = checkouts, plan, replan, listed
        self.spared = spared
        self.components, self.say, self.clock = components, say, clock
        self.ran, self.not_before = {}, 0

    def __call__(self, left, first):
        if left:  # after the last there is nothing a sync could change
            self.checkouts.turn()
            if by := self.listed.asked():
                raise Ended(f"ended here, as asked ({by})")
        now = self.checkouts.at()
        if left and now != self.plan["at"] and self.clock() >= self.not_before:
            left, first = self.again(left, first, now)
        if self.spared:
            left = self.spared(left, first, self.plan)
        if left:
            playbook, hosts, _ = left[0]
            known = now == self.plan["at"]
            for h in hosts:
                sources = {
                    r["component"]: r["source"]
                    for r in self.plan["behind"]
                    if known and (r["playbook"], r["host"]) == (playbook, h)
                }
                self.ran[playbook, h] = (now, sources)
            self.listed.enters(playbook)
        return left, first

    def again(self, left, first, now):
        moved = ", ".join(
            f"{Path(r).name} {self.plan['at'].get(r, '')[:8]} -> {c[:8]}"
            for r, c in now.items()
            if c != self.plan["at"].get(r)
        )
        try:
            made = self.replan()
        except Unplanned as why:
            self.not_before = self.clock() + self.AGAIN
            self.say(f"\nthe checkouts moved ({moved}), and what is behind now could not be asked ({why}): "
                     "going on with the plan there is", flush=True)  # fmt: skip
            return left, first
        rows = [r for r in made["behind"] if not self.has_run(r, made["at"])]
        runs, _ = plan(
            rows, made["ranks"], made["limit"], made["only"], made["skip"], made["first"], made["hosts"]
        )
        self.plan = made
        self.components.update({p: names for p, _, names in runs})
        old, new = {p for p, _, _ in left}, {p for p, _, _ in runs}
        self.say(f"\nthe checkouts moved ({moved}): planned again, {len(runs)} playbooks left, "
                 f"{len(new - old)} of them new, {len(old - new)} no longer behind", flush=True)  # fmt: skip
        return runs, made["first"]

    def has_run(self, row, at):
        """Whether this run ran ROW's playbook on its host for the source ROW asks for."""
        then, sources = self.ran.get((row["playbook"], row["host"]), (None, {}))
        name = row["component"]
        return then == at or (name in sources and sources[name] == row["source"])


class Prometheus:
    """One Prometheus that says what is behind, as roles/prometheus_paths places it on
    HOST: its PORT, the file it reads the expected component state from (EXPECTED; None
    where the config does not say), the host's component RECORD and the SCOPE it watches
    (monitoring_scope)."""

    def __init__(self, host, port, expected, record, scope):
        self.host, self.port, self.expected, self.record, self.scope = host, port, expected, record, scope

    def url(self, path, **params):
        return f"http://127.0.0.1:{self.port}{path}?" + urllib.parse.urlencode(
            params, quote_via=urllib.parse.quote
        )

    def watched(self, hosts):
        """The hosts of HOSTS it says what is behind for: its own alone (scope host), or all."""
        return [self.host] if self.scope == "host" else list(hosts)


class Monitoring:
    """Every Prometheus of the config that says what is behind: the first host, in
    inventory order, the prometheus component is on, or with monitoring_scope host each
    of them, which watches its own host alone. The config's expected state is computed
    once for all of them (component_expected.state), and each question goes to all of
    them in one Ansible run, which asks the hosts side by side: one Prometheus per
    standalone server took a run per question and per server, one after another, and the
    state once per server (seven minutes for five servers, 2026-12-14). Asked at their
    loopback addresses through Ansible, which reaches every host of the inventory
    whatever the cluster's firewall; never with sudo."""

    def __init__(self, config_dir=CONFIG, run=subprocess.run, sleep=time.sleep, state=None):
        import component_expected

        self.config_dir, self.run, self.sleep = Path(config_dir), run, sleep
        self.state = state or component_expected.state(config_dir)
        config = settings.Config(settings.site_tree(config_dir))
        owner_map = settings.owners(settings.Tree(ROOT), private=True)
        order = component_expected._components_filter().machines(dict(config.group_hosts))
        hosts = [h for h in order if self.state.states.get(h, {}).get("prometheus") in ("present", "kept")]
        if not hosts:
            sys.exit(f"no host of {config_dir}/inventory runs Prometheus: the monitoring says what is behind")
        self.hosts, self.unported, self.host_key = config.in_order, {}, config.host_key
        values = component_expected.Values.of(config, hosts[0], owner_map)
        info = component_expected.value(values.get("cluster_info"), values)
        # The cluster in the notes of the runs (deploy_runs): its system ID, else its config.
        self.cluster = str((info.get("name") if isinstance(info, dict) else "") or self.config_dir.resolve())
        self.prometheuses = [self._prometheus(component_expected, config, owner_map, hosts[0])]
        if self.prometheuses[0].scope == "host":
            self.prometheuses += [
                self._prometheus(component_expected, config, owner_map, h) for h in hosts[1:]
            ]

    @staticmethod
    def _prometheus(component_expected, config, owner_map, host):
        values = component_expected.Values.of(config, host, owner_map)
        got = {k: component_expected.value(values.get(k), values)
               for k in ("prometheus_port", "component_expected_dir", "component_expected_file", "monitoring_scope",
                         "deepops_component_record")}  # fmt: skip
        scope, record = got.pop("monitoring_scope"), got.pop("deepops_component_record")
        if not str(got["prometheus_port"]).isdigit():
            sys.exit(f"prometheus_port of {host} is not a port: {got['prometheus_port']}")
        expected = (
            None
            if any(isinstance(v, component_expected.Unchecked) for v in got.values())
            else f"{got['component_expected_dir']}/{got['component_expected_file']}"
        )
        return Prometheus(host, int(got["prometheus_port"]), expected, record, scope)

    def tasks(self, module, args, without=False):
        """Each host's result of one ad-hoc MODULE task, with its own ARGS ({host: {key:
        value}}, the same keys for each), in one Ansible run: {host: result}. The values
        reach the module through extra variables, which Ansible templates: one holding a
        template is refused. A host that cannot be reached ends the run, or with WITHOUT is
        left out of the result while another answers."""
        hosts = list(args)
        keys = sorted({k for a in args.values() for k in a})
        for host, a in args.items():
            if sorted(a) != keys:
                raise ValueError(f"{host}: arguments {sorted(a)}, not {keys}")
            if any(m in str(v) for v in a.values() for m in ("{{", "{%", "{#")):
                raise ValueError(f"{host}: an argument holds a template: {a}")
        ansible = Path(sys.executable).with_name("ansible")
        env = dict(settings.CLEAN_ENV, ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
                   ANSIBLE_INVENTORY=str(self.config_dir.resolve() / "inventory"))  # fmt: skip
        template = json.dumps({k: f"{{{{ deploy_args[inventory_hostname][{k!r}] }}}}" for k in keys})
        with tempfile.NamedTemporaryFile("w", suffix=".json") as extra:
            json.dump({"deploy_args": args}, extra)
            extra.flush()
            out = self.run(
                [str(ansible) if ansible.exists() else "ansible", ",".join(hosts), "-m", module, "-a", template,
                 "-e", f"@{extra.name}"],
                cwd=ROOT, capture_output=True, text=True, errors="replace", env=env,
            )  # fmt: skip
        try:
            got = json.loads(out.stdout)["plays"][0]["tasks"][0]["hosts"]
        except (ValueError, KeyError, IndexError):
            got = {}
        missing = [h for h in hosts if h not in got or got[h].get("unreachable")]
        if missing and not (without and len(missing) < len(hosts)):
            said = (out.stderr.strip().splitlines() or ["no output"])[-1]
            sys.exit(f"could not reach {', '.join(missing)} through ansible (exit {out.returncode}): {said}")
        return {h: got[h] for h in hosts if h not in missing}

    def api(self, prometheuses, path, **params):
        """{host: the data of Prometheus' HTTP API answer to PATH with PARAMS} for each of
        PROMETHEUSES; PARAMS' values may be callables of the Prometheus, for what differs."""
        args = {
            p.host: {
                "url": p.url(path, **{k: v(p) if callable(v) else v for k, v in params.items()}),
                "return_content": True,
            }
            for p in prometheuses
        }
        out = {}
        for host, result in self.tasks("ansible.builtin.uri", args).items():
            try:
                out[host] = result["json"]["data"]
            except (KeyError, TypeError):
                sys.exit(f"the Prometheus on {host} did not answer: {result.get('msg') or 'no result'}")
        return out

    def deployed(self):
        """{host: whether its component record (deepops_component_record, readable by
        everyone) names the prometheus component} for each Prometheus: until its first
        deploy there is no monitoring to ask (a new cluster's first deploy.py, 2026-12-14).
        One whose host cannot be reached (off) leaves self.prometheuses while another
        answers: nothing is known of what it watches, and the rest are deployed without it."""
        out = {}
        got = self.tasks(
            "ansible.builtin.slurp", {p.host: {"src": p.record} for p in self.prometheuses}, True
        )
        self.prometheuses = [p for p in self.prometheuses if p.host in got]
        for p in self.prometheuses:
            result = got[p.host]
            if result.get("failed"):
                if "not found" in str(result.get("msg", "")):
                    out[p.host] = False
                    continue
                sys.exit(f"could not read {p.host}:{p.record}: {result.get('msg') or 'no result'}")
            components = json.loads(base64.b64decode(result["content"])).get("components") or {}
            out[p.host] = (components.get("prometheus") or {}).get("state") in ("present", "kept")
        return out

    def ask(self, prometheuses, expr):
        """The label sets of the instant query EXPR, from each of PROMETHEUSES, in their order."""
        got = self.api(prometheuses, "/api/v1/query", query=expr)
        return [r["metric"] for p in prometheuses for r in got[p.host]["result"]]

    def textfile(self):
        """This checkout's expected component state for the config, as the file reads."""
        import component_expected

        return component_expected.textfile(self.state, component_playbooks.playbooks())

    def refresh(self, prometheuses, wait=120, every=10):
        """Write the expected component state of this checkout and config where each of
        PROMETHEUSES' node_exporter reads it, as sync.py does on its own host, then wait
        until their rules have read it: what is behind is judged against what this checkout
        deploys. A Prometheus on another machine kept the export of its last prometheus.yml
        run, and the list missed every change since (2026-12-14). {host: True once read;
        False (said) where the controller's account may not write there (not in the
        administrators' group, roles/textfile_keep) or the rules did not read it in time}."""
        done = {}
        for p in prometheuses:
            if not p.expected:
                print(
                    f"the expected component state of {p.host} is not where this config says it is: not refreshed"
                )
                done[p.host] = False
        writable = [p for p in prometheuses if p.expected]
        if not writable:
            return done
        with tempfile.NamedTemporaryFile("w", suffix=".prom") as f:
            f.write(self.textfile() + "\n")
            f.flush()
            wrote = self.tasks(
                "ansible.builtin.copy",
                {p.host: {"src": f.name, "dest": p.expected, "mode": "0644"} for p in writable},
            )
        pending = []
        for p in writable:
            if wrote[p.host].get("failed"):
                print(
                    f"could not write {p.host}:{p.expected} ({wrote[p.host].get('msg')}): judged against its last prometheus.yml run"
                )
                done[p.host] = False
            elif not wrote[p.host].get("changed"):
                done[p.host] = True
            else:
                pending.append(p)
        if not pending:
            return done
        stats = self.tasks(
            "ansible.builtin.stat", {p.host: {"path": p.expected, "get_checksum": False} for p in pending}
        )
        mtime = {p.host: int(stats[p.host]["stat"]["mtime"]) for p in pending}

        def series(p):
            return f'node_textfile_mtime_seconds{{host="{p.host}",file=~".*/{Path(p.expected).name}"}}'

        # When Prometheus, by its own clock, first answered with the new file, held: an
        # evaluation after that has read it. Not the scrape's own time: a scrape is stamped
        # at its start and stored at its end, and an evaluation between the two read the
        # state before (2026-12-24: one server's list was the last commit's).
        answered = {}
        for _ in range(max(1, wait // every)):
            self.sleep(every)
            unseen = [p for p in pending if p.host not in answered]
            if unseen:
                seen = self.api(unseen, "/api/v1/query", query=lambda p: f"{series(p)} == {mtime[p.host]}")
                answered.update(
                    {h: float(r["result"][0]["value"][0]) for h, r in seen.items() if r["result"]}
                )
            read = [p for p in pending if p.host in answered]
            if read:
                rules = self.api(read, "/api/v1/rules", type="record")
                for p in read:
                    if evaluated(rules[p.host], BEHIND) > answered[p.host]:
                        done[p.host] = True
            pending = [p for p in pending if p.host not in done]
            if not pending:
                return done
        for p in pending:
            print(
                f"Prometheus on {p.host} did not read the new expected state in {wait} s: judged against the last one"
            )
            done[p.host] = False
        return done


def evaluated(rules, name):
    """When the group of the recording rule NAME was last evaluated (Unix time), from
    /api/v1/rules' data; 0 without it."""
    for group in rules.get("groups") or []:
        if any(r.get("name") == name for r in group.get("rules") or []):
            stamp = re.sub(r"(\.\d{6})\d*", r"\1", group.get("lastEvaluation") or "").replace("Z", "+00:00")
            try:
                return datetime.datetime.fromisoformat(stamp).timestamp()
            except ValueError:
                return 0.0
    return 0.0


def undeployed(state, hosts):
    """The label sets the monitoring would give HOSTS before anything was deployed, as
    its rule deepops:component_pending:info (reason never) has them, from the config's
    expected STATE (component_expected.state): every component the deploy wants present
    on a host and the site does not hold back there is behind, with its playbook. So is one it wants where the host has the hardware (the GPU and BMC
    exporters): the config cannot say whether it has, its playbook reads it there and
    leaves a host without it as it is. Left out, a new cluster had neither exporter and
    nothing said so (2026-12-26)."""
    import component_expected

    wants = ("present", component_expected.IF_HARDWARE)
    return [
        {"host": host, "component": component, "playbook": state.playbooks.get(host, {}).get(component, "")}
        for host in hosts
        for component, want in sorted(state.states.get(host, {}).items())
        if want in wants and component not in state.holds.get(host, {})
    ]


def rule(record, rules=RULES):
    """The expression of the recording rule RECORD in this checkout's rules, to ask as it
    is: a Prometheus whose rules are older than the checkout's answers it too."""
    for path in sorted(Path(rules).glob("*.yml")):
        for group in (yaml_load.load(path.read_text()) or {}).get("groups") or []:
            for r in group.get("rules") or []:
                if r.get("record") == record:
                    return r["expr"]
    raise KeyError(f"no recording rule {record} in {rules}")


def monitoring(config_dir=CONFIG, say=print, **kw):
    """The metrics' label sets, with this checkout's expected state: what is behind, from
    every Prometheus that watches some host; the hosts that export no component record,
    said; what the node images are behind on; and the Monitoring that was asked, with what
    of the deploy is not ported to a host's platform (unported, {component: [host]}). Where Prometheus was never deployed there is nothing
    to ask: each host it would watch is new, and everything the deploy gives it is behind
    (undeployed()). A host that answers and exports no record is judged so by the rules
    themselves (deepops:component_record_unreported:info), asked as this checkout's rules
    have it (rule()) and judged here as a new one is: a Prometheus whose rules predate it
    would say nothing of them."""
    behind, unreported, images = [], [], []
    m = Monitoring(config_dir, **kw)
    asked = [p.host for p in m.prometheuses]
    deployed = m.deployed()
    if off := [h for h in asked if h not in deployed]:
        say(f"{', '.join(off)} cannot be reached: nothing is deployed there now. Run this again once back")
    live = [p for p in m.prometheuses if deployed[p.host]]
    found = []
    for p in m.prometheuses:
        if not deployed[p.host]:
            new = p.watched(m.hosts)
            say(f"no Prometheus deployed on {p.host} yet: all of {', '.join(new)} counts as behind")
            found.append(undeployed(m.state, new))
            unreported += [h for h in new if h not in unreported]
    if live:
        m.refresh(live)
        found.append(m.ask(live, BEHIND))
        images = m.ask(live, IMAGES)
        for s in m.ask(live, UNPORTED):
            m.unported.setdefault(s["component"], []).append(s["host"])
        silent = sorted({s["host"] for s in m.ask(live, rule(UNREPORTED))} - set(unreported), key=m.host_key)
        if silent:
            say(
                f"{', '.join(silent)} export no component record ({RECORDER} not deployed there): nothing "
                f"there can be compared, so all it should have counts as behind, {RECORDER} first"
            )
            found.append(undeployed(m.state, silent))
            unreported += silent
    for x in (x for got in found for x in got):
        if x not in behind:
            behind.append(x)
    return [behind, sorted(unreported, key=m.host_key), images, m]


def names(text):
    """The names TEXT lists; none for an option not given. One given with nothing in it (an
    unset variable of a script) is refused: it read as every host and every playbook."""
    if text is None:
        return ()
    listed = tuple(n for n in re.split(r"[,\s]+", text) if n)
    if not listed:
        raise Unknown("--limit, --only and --skip name something, or are left out")
    return listed


class Unknown(ValueError):
    """A name of --only, --skip or --limit that names nothing here, or no name at all."""


def known(asked, there, what):
    """ASKED, each one of THERE; Unknown names the ones that are not, with what comes near:
    a misspelt --only read as "nothing is behind", and a misspelt --skip skipped nothing."""
    wrong = [n for n in asked if n not in there]
    if not wrong:
        return asked
    said = []
    for n in wrong:
        near = difflib.get_close_matches(n, sorted(there), n=3)
        said.append(f"{n}{' (' + ', '.join(near) + '?)' if near else ''}")
    raise Unknown(f"no such {what}: {'; '.join(said)}")


def playbook_names(text, root=ROOT):
    """The playbooks TEXT names, by name (nhc), file or path: their names."""
    entries = [*component_playbooks.playbooks(root).values(),
               *(e.get("playbook") or "" for e in component_playbooks.managed(root).values())]  # fmt: skip
    there = {Path(p).stem for e in entries for p in component_playbooks.candidates(e) if p}
    return known(tuple(Path(n).stem for n in names(text)), there, "playbook")


def limited(text, config_dir=CONFIG):
    """The hosts TEXT names, a group of the inventory as its hosts."""
    asked = names(text)
    if not asked:
        return ()
    config = settings.Config(settings.site_tree(config_dir))
    known(asked, set(config.hosts) | set(config.group_hosts), "host or group")
    return tuple(dict.fromkeys(h for n in asked for h in config.group_hosts.get(n, [n])))


SYNC = " (uv run scripts/deepops/sync.py)"


def unsynced(config_dir=CONFIG, root=ROOT):
    """What this clone lacks of its origins, or holds of its own, in sync.py's words, and
    the collections it pins and does not have installed: a deploy brings what is here, and
    would call a change pushed and not synced nothing."""
    said = sync.uninstalled()
    for repo in (root, config_dir):
        if not (repo / ".git").exists():
            continue
        if why := sync.fetch(repo):
            said.append(f"{repo.name}: its origin could not be asked ({why.splitlines()[-1]}){SYNC}")
            continue
        words, _, _ = sync.forward(repo, True)
        if "up to date" not in words and "detached HEAD" not in words:
            said.append(words + SYNC)
    return said


def become_password(prompt, stdin=None, call=subprocess.run):
    """The sudo password: asked on the terminal, else the first line of standard input
    (none: empty), since getpass on no terminal reads stdin and fails at its end. Not asked
    where sudo wants none of this operator (-k: whatever it remembers of an earlier one)."""
    stdin = stdin or sys.stdin
    if stdin.isatty():
        if call(["sudo", "-k", "-n", "true"], capture_output=True).returncode == 0:
            return ""
        return getpass.getpass(prompt)
    return stdin.readline().removesuffix("\n")


def gathered(args, say=print):
    """What is behind now and how to run it, as ARGS chooses, with the checkouts standing
    still meanwhile: {at (Checkouts.at), limit, only, skip, behind (the rows of BEHIND, each
    with the source this checkout deploys), ranks, first, hosts (their order)}, which --plan-to writes as JSON and
    Turns reads; and what the caller says of it alone: (the plan, images, again (run_again's
    lines), notes, asked (the Monitoring))."""
    only, skip, limit = playbook_names(args.only), playbook_names(args.skip), limited(args.limit)
    with Checkouts(say=say) as checkouts:
        behind, unreported, samples, asked = monitoring()
        notes = deploy_runs.unfinished(asked.cluster)
        left, again = run_again(notes, asked.state.playbooks, asked.state.holds, asked.unported)
        behind = behind + [{**row, "unended": True} for row in left]
        for row in behind:
            row["source"] = asked.state.sources.get(row["host"], {}).get(row["component"])
        made = {
            "at": checkouts.at(), "limit": limit, "only": only, "skip": skip,
            "behind": [{k: r.get(k) or "" for k in ("host", "component", "playbook", "source", "unended")}
                       for r in behind],
            "ranks": order(behind=[r.get("playbook") for r in behind], records_first=bool(unreported)),
            "first": component_playbooks.movers()[:1], "hosts": asked.hosts,
        }  # fmt: skip
    return made, images_behind(samples), again, notes, asked


def planned_again(args, call=subprocess.run):
    """gathered()'s plan from the checkout as it is now, worked out by its own deploy.py: this
    process holds the code of the one before, whose sources may be made another way."""
    choice = [f"--{k}={getattr(args, k)}" for k in ("limit", "only", "skip") if getattr(args, k) is not None]
    with tempfile.NamedTemporaryFile(suffix=".json") as f:
        done = call(
            [sys.executable, str(ROOT / "scripts/deepops/deploy.py"), *choice, "--plan-to", f.name],
            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        try:
            if done.returncode:
                raise ValueError(f"exit {done.returncode}")
            made = json.loads(Path(f.name).read_text())
            missing = {"at", "limit", "only", "skip", "behind", "ranks", "first", "hosts"} - set(made)
            if missing:
                raise ValueError(f"the newer deploy.py gives no {', '.join(sorted(missing))}")
        except ValueError as why:
            said = (done.stderr.strip() or done.stdout.strip()).splitlines()
            raise Unplanned(f"{why}{': ' + said[-1] if said else ''}") from None
    return made


def times(took):
    """The lines of TOOK ([(playbook, seconds)]), the slowest first."""
    rows = sorted(took, key=lambda t: -t[1])
    return [f"  {int(s) // 60:4d}:{int(s) % 60:02d}  {playbook}" for playbook, s in rows]


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--list", action="store_true", help="say what is behind and run nothing")
    parser.add_argument(
        "--check", action="store_true", help="preview each run (--check --diff), change nothing"
    )
    parser.add_argument(
        "--previews", choices=deploy_previews.MODES,
        help="on: a playbook whose preview has nothing to do is recorded, not run; tell: all run, and the end "
        f"says what that would have spared; off (default: {deploy_previews.MODE}, for a deploy of all that is behind)",
    )  # fmt: skip
    parser.add_argument("-l", "--limit", help="these hosts alone (comma-separated)")
    parser.add_argument("--only", help="these playbooks alone, by name (nhc,coredump)")
    parser.add_argument("--skip", help="not these playbooks")
    parser.add_argument(
        "--images", action="store_true", help="build the node images that are behind, and deploy nothing else"
    )
    parser.add_argument(
        "--stop", action="store_true", help="end this account's running deploy after the playbook it is in"
    )
    parser.add_argument("--plan-to", metavar="FILE", help=argparse.SUPPRESS)  # planned_again()'s
    args = parser.parse_args(argv)
    chosen = any(given is not None for given in (args.limit, args.only, args.skip))
    if args.stop:
        if chosen or args.list or args.check or args.images:
            parser.error("--stop ends the running deploy, and takes nothing with it")
        lines = deploy_stop.stop()
        print("\n".join(lines) or "no deploy of this account runs")
        return 0 if lines else 1
    if args.images and (chosen or args.check):
        parser.error(
            "--images builds every node image that is behind, by itself: no -l, --only, --skip or --check"
        )
    try:
        for read, given in ((playbook_names, args.only), (playbook_names, args.skip), (limited, args.limit)):
            read(given)
        if args.plan_to:
            Path(args.plan_to).write_text(json.dumps(gathered(args)[0]))
            return 0
        for line in unsynced():
            print(f"not deployed by this: {line}")
        made, images, again, notes, asked = gathered(args)
    except Unknown as why:
        parser.error(str(why))
    except Ended as why:
        print(why, file=sys.stderr)
        return sync.BUSY
    for n in (n for n in notes if n["playbook"] == IMAGE_PLAYBOOK):
        print(
            f"the last build of the node images did not end well ({n['why']}; {n['by']}, {n['since'][:16]})"
        )
        images = {**dict.fromkeys(n["hosts"], n["components"]), **images}
    for image, components in images.items():
        print(f"node image {image}: {', '.join(components)}")
    if args.images:
        if not images:
            print("no node image is behind")
        if args.list or not images:
            return 0
        password = become_password("node images. BECOME password (empty: sudo asks none): ")

        def build(_playbook, names, password):
            return build_images(password), names

        components = {IMAGE_PLAYBOOK: sorted({c for of in images.values() for c in of})}
        return deploy_runs.noted(build, asked.cluster, components)(IMAGE_PLAYBOOK, list(images), password)[0]
    if images:
        print("node images are built apart, a node boots the new one at its next reboot: deploy.py --images")
    runs, rest = plan(*(made[k] for k in ("behind", "ranks", "limit", "only", "skip", "first", "hosts")))
    for playbook, hosts, components in runs:
        print(f"{playbook}: {', '.join(components)} ({', '.join(hosts)})")
    for line in again:
        print(line)
    if rest:
        print(f"renewed by any whole run: {', '.join(rest)}")
    for line in component_playbooks.held_lines(asked.state.holds, asked.hosts, hosts=asked.hosts):
        print(f"held back by the site: {line}")
    for hosts, components in left_out(asked.unported, asked.hosts):
        print(
            f"not ported to their platform yet, so left out on {hosts}: {components} (docs/deepops/platforms.md)"
        )
    if not runs:
        print("nothing is behind")
    if args.list or not runs:
        return 0
    password = become_password(f"{len(runs)} playbooks. BECOME password (empty: sudo asks none): ")
    started, closing = time.time(), []
    if args.check:
        took = []
        ran = deploy_previews.previews(run, runs, password, took=took)
        done = deploy(runs, password, first=made["first"], run=lambda *_: next(ran))._replace(took=took)
        ran.close()
    else:
        _, why = deploy_runs.places()
        if why:
            print(f"a run that fails here is run again by this account's next deploy alone: {why}")
        components = {playbook: names for playbook, _, names in runs}
        checkouts, lock = Checkouts(), RunLock(asked.cluster)
        mode = args.previews or ("off" if chosen else deploy_previews.MODE)
        with (
            contextlib.closing(lock),
            contextlib.closing(checkouts),
            deploy_stop.Listed() as listed,
            deploy_previews.Spared(
                mode, run, recording(password), lock.hold, deploy_previews.Notes(asked.cluster), password
            ) as spared,
        ):
            noted = deploy_runs.noted(spared.ran, asked.cluster, components)
            turns = Turns(checkouts, made, lambda: planned_again(args), listed, components, spared=spared)
            done = deploy(runs, password, first=made["first"], run=noted, turn=turns)
            closing = spared.closing()
    failed, tried = done.failed, {playbook for playbook, _ in done.took}
    well = len(tried - {playbook for playbook, _ in failed})
    print(
        f"\n{well} of {len(tried) + len(done.left)} playbooks {'previewed' if args.check else 'done'} in {(time.time() - started) / 60:.0f} min, each one's minutes, the slowest first:"
    )
    for line in [*times(done.took), *closing]:
        print(line)
    for playbook, why in failed:
        print(f"  {why}: {playbook}")
    if any(why != "not run" for _, why in failed):
        print(
            "why, task by task: uv run ara playbook list, then ara result list --playbook ID --status failed"
        )
    if failed:
        again = ",".join(Path(playbook).stem for playbook, _ in failed)
        print(f"then only these again: uv run scripts/deepops/deploy.py --only {again}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
