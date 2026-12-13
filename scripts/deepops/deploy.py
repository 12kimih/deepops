#!/usr/bin/env python3
"""Deploy everything the hosts run from older code or config, in one command.

Playbooks picked by hand leave the rest behind, and in one `ansible-playbook a b c` a
host that fails in a takes b and c from every host. This asks the monitoring what is
behind (deepops:component_behind:info, the alerts ComponentNotDeployed and
ComponentNeverDeployed) on the host the config runs Prometheus on, through Ansible
there (any machine that deploys reaches it, whatever the cluster's firewall), orders it
as the site's deploy does, and runs each playbook by
itself on the hosts that lack it: one that fails is said at the end and stops no other.
What the site holds back (deepops_deploy_holds) is never run, and always said with its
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

import getpass
import json
import re
import shutil
import subprocess
import sys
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


def monitor(config_dir=CONFIG):
    """(host, port) of the config's Prometheus, as roles/prometheus_paths places it
    (prometheus_host, prometheus_port): the first host, in inventory order, the
    prometheus component is on."""
    import component_expected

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
    values = {name: v for name, (v, _) in config.resolve(hosts[0], owner_map).items()}
    port = component_expected.value(values.get("prometheus_port"), values)
    if isinstance(port, component_expected.Unchecked) or not str(port).isdigit():
        sys.exit(f"prometheus_port of {hosts[0]} is not a port: {port}")
    return hosts[0], int(port)


def ask(host, port, expr, config_dir=CONFIG, run=subprocess.run):
    """The label sets of the instant query EXPR, asked of the Prometheus on HOST at its
    own loopback address through Ansible, which reaches every host of the inventory."""
    ansible = Path(sys.executable).with_name("ansible")
    url = f"http://127.0.0.1:{port}/api/v1/query?" + urllib.parse.urlencode(
        {"query": expr}, quote_via=urllib.parse.quote
    )
    env = dict(settings.CLEAN_ENV, ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
               ANSIBLE_INVENTORY=str(Path(config_dir).resolve() / "inventory"))  # fmt: skip
    out = run(
        [str(ansible) if ansible.exists() else "ansible", host, "-m", "ansible.builtin.uri", "-a", f"url={url} return_content=true"],
        cwd=ROOT, capture_output=True, text=True, errors="replace", env=env,
    )  # fmt: skip
    try:
        result = json.loads(out.stdout)["plays"][0]["tasks"][0]["hosts"][host]
    except (ValueError, KeyError, IndexError):
        said = (out.stderr.strip().splitlines() or ["no output"])[-1]
        sys.exit(f"could not ask the Prometheus on {host} (ansible exit {out.returncode}): {said}")
    try:
        return [r["metric"] for r in result["json"]["data"]["result"]]
    except (KeyError, TypeError):
        sys.exit(f"the Prometheus on {host} did not answer: {result.get('msg') or 'no result'}")


def monitoring(config_dir=CONFIG):
    """The metrics' label sets: what is behind, what the site holds back."""
    host, port = monitor(config_dir)
    return [ask(host, port, q, config_dir) for q in (BEHIND, HELD)]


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
