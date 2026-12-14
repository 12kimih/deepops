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
Where Prometheus is not deployed yet (a new cluster), every component the deploy wants
present on the hosts it would watch is behind: the first run is the whole deploy. What the site holds back (deepops_deploy_holds) is never run, and always said with its
reason. The sudo password is asked once and handed to each run on its standard input,
never in a file or an argument; left empty, the runs give sudo none (hosts whose sudo
asks for none).

Usage (from the deepops directory, as yourself):
  uv run scripts/deepops/deploy.py --list            # what is behind, and where
  uv run scripts/deepops/deploy.py -l gpu5           # a first host
  uv run scripts/deepops/deploy.py                   # every host
  uv run scripts/deepops/deploy.py --skip grafana,nfs-server
  uv run scripts/deepops/deploy.py --only nhc,coredump
"""

import base64
import datetime
import getpass
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import component_playbooks  # noqa: E402
import repo_files  # noqa: E402
import settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
BEHIND = "deepops:component_behind:info"
HELD = "count by (component, reason) (deepops_component_held_info)"
# ansible-playbook's exit code for an unreachable host, and plugins/callback/become_check's
# for a refused sudo password.
UNREACHABLE = 4


def order(root=ROOT, behind=()):
    """The playbooks in the order to run them: those the rest refuse to run without, then
    the site deploy's imports, each at its first place. The site's deploy is its kind's
    (repo_files.KINDS): the one that imports the most of the playbooks BEHIND."""
    imports = {d: repo_files.imports(lambda rel: (root / rel).read_text(), d) for d in repo_files.DEPLOYS}
    site = max(imports, key=lambda d: len(set(imports[d]) & set(behind)))  # ties: the first, Slurm's
    return list(dict.fromkeys(component_playbooks.movers(root)[:1] + imports[site]))


def plan(samples, ranks, limit=(), only=(), skip=()):
    """([(playbook, its hosts behind, their components)] in RANKS' order, a playbook it
    does not hold last; the components behind that name no playbook). SAMPLES: the
    metric's label sets. LIMIT: these hosts alone; ONLY, SKIP: playbook names (nhc)."""
    found, rest = {}, set()
    for s in samples:
        if limit and s["host"] not in limit:
            continue
        playbook = s.get("playbook") or ""
        if not playbook:
            rest.add(s["component"])
            continue
        name = Path(playbook).stem
        if name in skip or only and name not in only:
            continue
        hosts, components = found.setdefault(playbook, (set(), set()))
        hosts.add(s["host"])
        components.add(s["component"])
    place = {p: i for i, p in enumerate(ranks)}
    runs = sorted(found, key=lambda p: (place.get(p, len(place)), p))
    return [(p, sorted(found[p][0]), sorted(found[p][1])) for p in runs], sorted(rest)


def run(playbook, hosts, password):
    tool = shutil.which("ansible-playbook", path=str(Path(sys.executable).parent)) or "ansible-playbook"
    if not password:  # ansible-playbook refuses an empty password file
        return subprocess.run(
            [tool, "-l", ",".join(hosts), playbook], cwd=ROOT, stdin=subprocess.DEVNULL
        ).returncode
    argv = [tool, "--become-password-file", "-", "-l", ",".join(hosts), playbook]  # -: standard input
    return subprocess.run(argv, cwd=ROOT, input=password.encode() + b"\n").returncode


def deploy(runs, password, first=(), run=run, say=print):
    """Run each of RUNS; the ones that failed, as (playbook, exit code or why). A refused
    password or an unreachable cluster at the very start, or a failure of one of FIRST
    (which the others refuse to run without), ends it: the rest is returned as not run."""
    failed, done = [], 0
    for i, (playbook, hosts, _) in enumerate(runs):
        say(f"\n== {i + 1}/{len(runs)} {playbook} ({', '.join(hosts)})", flush=True)
        code = run(playbook, hosts, password)
        if code == 0:
            done += 1
            continue
        failed.append((playbook, f"exit {code}"))
        if playbook in first or (code == UNREACHABLE and not done):
            failed += [(p, "not run") for p, _, _ in runs[i + 1 :]]
            break
    return failed


class Monitor:
    """The config's Prometheus, as roles/prometheus_paths places it (prometheus_host,
    prometheus_port, component_expected_dir): the first host, in inventory order, the
    prometheus component is on, or HOST of them (HOSTS: all of them; SCOPE: the first's
    monitoring_scope). Asked at its loopback address through Ansible, which reaches every
    host of the inventory whatever the cluster's firewall; never with sudo."""

    def __init__(self, config_dir=CONFIG, run=subprocess.run, sleep=time.sleep, host=None):
        import component_expected

        self.config_dir, self.run, self.sleep = Path(config_dir), run, sleep
        tree = settings.Tree(ROOT)
        config = settings.Config(settings.site_tree(config_dir))
        owner_map = settings.owners(tree, private=True)
        states = component_expected.desired(tree, config, owner_map)
        order = component_expected._components_filter().machines(
            {**config.group_hosts, "all": list(config.hosts)}
        )
        hosts = [h for h in order if states.get(h, {}).get("prometheus") in ("present", "kept")]
        if not hosts:
            sys.exit(f"no host of {config_dir}/inventory runs Prometheus: the monitoring says what is behind")
        self.hosts, self.host = hosts, host or hosts[0]
        values = {name: v for name, (v, _) in config.resolve(self.host, owner_map).items()}
        got = {k: component_expected.value(values.get(k), values)
               for k in ("prometheus_port", "component_expected_dir", "component_expected_file", "monitoring_scope",
                         "deepops_component_record")}  # fmt: skip
        self.scope = got.pop("monitoring_scope")
        self.record = got.pop("deepops_component_record")
        if not str(got["prometheus_port"]).isdigit():
            sys.exit(f"prometheus_port of {self.host} is not a port: {got['prometheus_port']}")
        self.port = int(got["prometheus_port"])
        self.expected = (
            None
            if any(isinstance(v, component_expected.Unchecked) for v in got.values())
            else f"{got['component_expected_dir']}/{got['component_expected_file']}"
        )

    def task(self, module, args):
        """The host's result of one ad-hoc MODULE task with ARGS (key=value)."""
        ansible = Path(sys.executable).with_name("ansible")
        env = dict(settings.CLEAN_ENV, ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
                   ANSIBLE_INVENTORY=str(self.config_dir.resolve() / "inventory"))  # fmt: skip
        out = self.run(
            [str(ansible) if ansible.exists() else "ansible", self.host, "-m", module, "-a", args],
            cwd=ROOT, capture_output=True, text=True, errors="replace", env=env,
        )  # fmt: skip
        try:
            return json.loads(out.stdout)["plays"][0]["tasks"][0]["hosts"][self.host]
        except (ValueError, KeyError, IndexError):
            said = (out.stderr.strip().splitlines() or ["no output"])[-1]
            sys.exit(f"could not reach {self.host} through ansible (exit {out.returncode}): {said}")

    def api(self, path, **params):
        """The data of Prometheus' HTTP API answer to PATH with PARAMS."""
        url = f"http://127.0.0.1:{self.port}{path}?" + urllib.parse.urlencode(
            params, quote_via=urllib.parse.quote
        )
        result = self.task("ansible.builtin.uri", f"url={url} return_content=true")
        try:
            return result["json"]["data"]
        except (KeyError, TypeError):
            sys.exit(f"the Prometheus on {self.host} did not answer: {result.get('msg') or 'no result'}")

    def deployed(self):
        """Whether the host's component record (deepops_component_record, readable by
        everyone) names the prometheus component: until its first deploy there is no
        monitoring to ask (a new cluster's first deploy.py, 2026-12-14)."""
        got = self.task("ansible.builtin.slurp", f"src={self.record}")
        if got.get("failed"):
            if "not found" in str(got.get("msg", "")):
                return False
            sys.exit(f"could not read {self.host}:{self.record}: {got.get('msg') or 'no result'}")
        components = json.loads(base64.b64decode(got["content"])).get("components") or {}
        return (components.get("prometheus") or {}).get("state") in ("present", "kept")

    def watched(self, hosts):
        """The hosts of HOSTS this Prometheus says what is behind for: its own alone
        (monitoring_scope host), or all."""
        return [self.host] if self.scope == "host" else list(hosts)

    def ask(self, expr):
        """The label sets of the instant query EXPR."""
        return [r["metric"] for r in self.api("/api/v1/query", query=expr)["result"]]

    def state(self):
        """This checkout's expected component state for the config, as the file reads."""
        made = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/component_expected.py"), "--config", str(self.config_dir), "textfile"],
            cwd=ROOT, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        if made.returncode != 0:
            sys.exit(
                f"component_expected.py failed: {(made.stderr.strip().splitlines() or ['no output'])[-1]}"
            )
        return made.stdout

    def refresh(self, wait=120, every=10):
        """Write the expected component state of this checkout and config where the host's
        node_exporter reads it, as sync.py does on its own host, then wait until the rules
        have read it: what is behind is judged against what this checkout deploys. A
        Prometheus on another machine kept the export of its last prometheus.yml run, and
        the list missed every change since (2026-12-14). True once read; False (said) where
        the controller's account may not write there (roles/textfile_keep: root's) or the
        rules did not read it in time."""
        if not self.expected:
            print(
                f"the expected component state of {self.host} is not where this config says it is: not refreshed"
            )
            return False
        with tempfile.NamedTemporaryFile("w", suffix=".prom") as f:
            f.write(self.state() + "\n")
            f.flush()
            wrote = self.task("ansible.builtin.copy", f"src={f.name} dest={self.expected} mode=0644")
        if wrote.get("failed"):
            print(
                f"could not write {self.host}:{self.expected} ({wrote.get('msg')}): judged against its last prometheus.yml run"
            )
            return False
        if not wrote.get("changed"):
            return True
        mtime = int(
            self.task("ansible.builtin.stat", f"path={self.expected} get_checksum=false")["stat"]["mtime"]
        )
        series = f'node_textfile_mtime_seconds{{host="{self.host}",file=~".*/{Path(self.expected).name}"}}'
        # The first scrape seen with the new file, held: the latest one moves every
        # interval, and an evaluation rarely came after it.
        scraped = None
        for _ in range(max(1, wait // every)):
            self.sleep(every)
            if scraped is None:
                seen = self.api("/api/v1/query", query=f"timestamp({series} == {mtime})")["result"]
                scraped = float(seen[0]["value"][1]) if seen else None
            if scraped is not None and evaluated(self.api("/api/v1/rules", type="record"), BEHIND) > scraped:
                return True
        print(
            f"Prometheus on {self.host} did not read the new expected state in {wait} s: judged against the last one"
        )
        return False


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


def monitors(config_dir=CONFIG, **kw):
    """Every Prometheus that says what is behind: the first, or with monitoring_scope host
    each, which watches its own host alone."""
    first = Monitor(config_dir, **kw)
    return [first] + (
        [Monitor(config_dir, host=h, **kw) for h in first.hosts[1:]] if first.scope == "host" else []
    )


def undeployed(config_dir, hosts):
    """The label sets the monitoring would give HOSTS before anything was deployed, as
    its rule deepops:component_pending:info (reason never) has them: every component the
    deploy wants present on a host and the site does not hold back is behind, with its
    playbook; and the site's holds."""
    import component_expected

    state = component_expected.state(config_dir)
    behind = [
        {"host": host, "component": component, "playbook": state.playbooks.get(host, {}).get(component, "")}
        for host in hosts
        for component, want in sorted(state.states.get(host, {}).items())
        if want == "present" and component not in state.holds
    ]  # fmt: skip
    held = [{"component": c, "reason": r} for c, r in sorted(state.holds.items())]
    return behind, held


def monitoring(config_dir=CONFIG, say=print):
    """The metrics' label sets, with this checkout's expected state: what is behind, what
    the site holds back, from every Prometheus that watches some host. Where Prometheus
    was never deployed there is nothing to ask: each host it would watch is new, and
    everything the deploy gives it is behind (undeployed())."""
    behind, held = [], []
    hosts = list(settings.Config(settings.site_tree(config_dir)).hosts)
    for prometheus in monitors(config_dir):
        if not prometheus.deployed():
            new = prometheus.watched(hosts)
            say(f"no Prometheus deployed on {prometheus.host} yet: all of {', '.join(new)} counts as behind")
            found = undeployed(config_dir, new)
        else:
            prometheus.refresh()
            found = [prometheus.ask(BEHIND), prometheus.ask(HELD)]
        for into, got in zip((behind, held), found):
            into += [m for m in got if m not in into]
    return [behind, held]


def names(text):
    return tuple(n for n in re.split(r"[,\s]+", text or "") if n)


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--list", action="store_true", help="say what is behind and run nothing")
    parser.add_argument("-l", "--limit", default="", help="these hosts alone (comma-separated)")
    parser.add_argument("--only", default="", help="these playbooks alone, by name (nhc,coredump)")
    parser.add_argument("--skip", default="", help="not these playbooks")
    args = parser.parse_args(argv)
    behind, held = monitoring()
    ranks = order(behind=[s.get("playbook") for s in behind])
    runs, rest = plan(behind, ranks, names(args.limit), names(args.only), names(args.skip))
    for playbook, hosts, components in runs:
        print(f"{playbook}: {', '.join(components)} ({', '.join(hosts)})")
    if rest:
        print(f"renewed by any whole run: {', '.join(rest)}")
    for h in held:
        print(f"held back by the site: {h['component']}: {h['reason']}")
    if not runs:
        print("nothing is behind")
    if args.list or not runs:
        return 0
    password = getpass.getpass(f"{len(runs)} playbooks. BECOME password (empty: sudo asks none): ")
    started = time.time()
    failed = deploy(runs, password, first=component_playbooks.movers()[:1])
    print(
        f"\n{len(runs) - len(failed)} of {len(runs)} playbooks done in {(time.time() - started) / 60:.0f} min"
    )
    for playbook, why in failed:
        print(f"  {why}: {playbook}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
