#!/usr/bin/env python3
"""Keep the example config, the site config and the docs honest.

    config_lint.py [--fix]              run every check
    config_lint.py [--fix] CHECK ...    run some, by the names below (each described
                                        here; tests/config-lint holds the list to CHECKS)

A role's defaults own each setting's default and a config states only what differs
(scripts/deepops/settings.py models both):

commented  config.example shows a setting commented at exactly its owner's default
           ("#name: value"), or marks a value a site might set "# example" (always so
           for a setting without a default). --fix writes the default.
redundant  no active line, in config.example or config/, equals what every host it
           decides would get without it, and none is overridden on every host. A site
           pinning a value on purpose says why in a "# site:" comment right above it.
           --fix comments the line out in config.example and deletes it in config/.
dead       every variable config.example or config/ sets or shows, and every role
           default, is read somewhere: a role, playbook, plugin or script, another
           value, or Kubespray (for config/ only when its inventory has Kubernetes hosts:
           a Slurm-only site's Kubespray settings are read by nothing it runs). A setting
           nothing reads misleads whoever sets it (a typo in config/ is one), and a
           default left unread is usually a task that was lost.
doc-paths  every repository path a document or a comment names (roles/..., playbooks/...,
           a role's tasks/x.yml) exists, so none sends a reader to a file that is gone.
doc-vars   every setting a document tells a reader to set (`name: value`) or lists in
           a table's first column is read somewhere, so a page never names a
           variable that was renamed or removed.
doc-limits every `ansible-playbook -l X playbooks/...` a document shows limits to hosts the
           play targets: -l only narrows a play's own hosts, so a group outside them
           (or one config.example/inventory does not know) runs nothing there.
doc-anchors every link to a section (page.md#heading, or #heading on the same page) names
           a heading the target page has, by GitHub's slug of it: a renamed or
           removed section left a table of contents pointing nowhere.
doc-repeats no document holds the same run of DOC_REPEAT text lines twice (code blocks
           aside, where a sample output may repeat): a section pasted in again by an
           edit (one page carried four sections twice, the copies already apart).
doc-gpu    every GPU command a document runs on a node through ansible or ssh goes
           through systemd-run: the Slurm login setup hides the GPUs from the ssh
           service, so nvidia-smi there finds none (the roles' tasks do the same).
retired    no config sets a setting deepops retired (the deploy would stop on it).
layers     no config sets deepops' own layer of a setting the site has one of (X_defaults
           beside X in the roles' defaults, slurm_conf_defaults beside slurm_conf): the
           site's value would replace deepops' layer whole, every key the site did not
           name dropped without a word. The site sets X, which goes over it.
switches   a component's switch that another host goes by (component_hosts: which hosts
           have it) is the same on every host of that kind of cluster, so each gets the
           same answer (2026-12-16: the quota switch stood on one host alone, and
           `usage` on the login nodes said no limit applied).
homes      where a directory serves the accounts, some host makes the people's homes
           (people_manage_accounts): without one, a new person has no home.
removals   deepops_component_removals names only components with removal: explicit
           in the registry (any other name fails every deploy).
retired-paths
           no config file or doc names a retired path (RETIRED_PATHS): it points people
           at nothing.
proxy-credentials
           no proxy URL in group_vars or host_vars holds a user and password: Ansible
           puts `environment:` on each module's command line, readable in ps.
magic-vars no setting reads Ansible's magic variable `vars` (vars['x'], hostvars[h].vars):
           it is empty here (kept_variables.py) and gone in ansible-core 2.24.
mapping-keys
           every `{{ name.key }}` a config's value reads names a key the setting has
           (in a role's defaults or a config), so a renamed key never renders empty.
cluster-names
           cluster_info's name and title follow the one scheme of names
           (cluster_tools.site.names: <org>-cluster, '<Org> cluster').
order      every list of QoS a config writes (the accounting file's own QoS, preempt and
           qos, a person's qos, a partition's AllowQos) ascends by their priority, those
           of one priority as the accounting file lists them: the order sq, qos, usage and
           every message have, so Slurm's files and commands show no other.
cpu-caps   where the submit policy marks each CPU-only job's CPUs with a license
           (cpu_job_license), every QoS caps a person's CPUs by that license: one way of
           counting on the whole ladder, and none that counts GPU jobs' CPUs once they
           may run on the QoS too.
qos-names  every --qos a site's pages and job examples (files/) show is a QoS its accounting
           file has, by today's name: none of the submit policy's renamed_qos, nor a pattern
           (high_*) of those alone. People copy these lines.
reach      every role default a config's value reads (through other config values too)
           is loaded wherever the setting is read: each role reading the setting has the
           role defining it among its dependencies, all the way down, or deploy_defaults
           (every deploy play's first role) has it. Else the deploy stops
           there on an undefined variable (2026-12-14: login_private_dirs_admins read
           people_admins, which no role of that play defined).
duplicates no variable file sets a key twice in one mapping: Ansible keeps the last and
           only warns, so the first value is lost without a failure.
vaulted    no variable file is vault-encrypted whole: its names are unseen by everything
           that reads the config without decrypting it (settings.py, the deploy preview,
           the component digests deploy.py judges by), so a change there reached no
           host. Vault each value inline (ansible-vault encrypt_string).
broadcast  no config value mentions a whole channel (<!channel>, <!here>, <!everyone>):
           what the administrators must act on mentions their group
           (slack_admin_group_id, roles/slack_defaults), everyone else is told by DM.
machines   no config value makes a list of hosts from groups but through machines
           (plugins/filter/machines.py): an image being built is a host of its nodes'
           groups with no address or facts of its own. tests/machines holds the roles and
           playbooks to the same rule.
shadow     no group or host has its variables in two places (all.yml beside all/, or
           all.yml beside all.yaml): Ansible reads one and drops the other without a
           word, so a whole file of settings can vanish when a directory appears.
copies     no site file equals config.example's: but for the inventory and its variables,
           which Ansible reads from the inventory directory alone, config.example's
           file is what the tools read while the site has none (scripts/common.sh
           deepops_config_file), so a copy says nothing and hides the next update.
           --fix deletes it.
sizes      every size a config or a role's defaults sets (SIZE_SETTINGS) is well formed
           (plugins/module_utils/sizes.py): binary-round (a power of two, or 1.5
           times one: 48, 64, 96, 128) in a binary unit of the form its tool reads
           (rsyslog's 1G and Kubernetes' 100G are decimal, Prometheus' and Docker's GB
           are not). A size a disk, a GPU or an upstream fixes is written as it is with
           "# as is: <whose>" on its line or the line above; settings that only ever
           carry such figures (a node's RealMemory, DefMemPerCPU, the I/O model's
           measured rates) are not in SIZE_SETTINGS. tests/config-lint holds the defaults
           to it, and every default that looks like a size to SIZE_SETTINGS.
channel-ids a warning, never a failure: a channel of slack_channels with no ID in
           slack_channel_ids, or slack_alert_channel set to a #name. Everything that
           posts takes an ID, which a rename never breaks; a name is looked up and
           stops working the day the channel is renamed (roles/slack_defaults).

Only paths and line numbers are printed for config/, which is private.
DEEPOPS_CONFIG_DIR selects the site config (default config/). Under the commit hook
(pre-commit sets PRE_COMMIT) the site config is read as its git repository last
committed it, and never fixed: pre-commit stashes this repository's unstaged edits but
never the site's, so one session's half-done edit would block every other's commit.
The site's own commit hook (scripts/deepops/config-pre-commit.sh, installed by
scripts/setup.sh) passes what it is committing as DEEPOPS_SITE_REV.
"""

import ast
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import jinja2
import yaml
from ansible.plugins.inventory import detect_range, expand_hostname_range

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
import cli  # noqa: E402
from cluster_tools import site as cluster_site  # noqa: E402  (the clusters' naming scheme)
from cluster_tools import sizes  # noqa: E402  (plugins/module_utils/sizes.py, the rule of a size)
import plugin_modules  # noqa: E402
import settings  # noqa: E402
from repo_files import tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config.example"
CONFIG = Path(os.environ.get("DEEPOPS_CONFIG_DIR", ROOT / "config"))
# ASCII: a path is ASCII, and a Korean particle written against one ("scripts/check.sh가")
# is not part of it (Python's \w would take Hangul too).
PATH = re.compile(
    r"(?<![\w./-])((?:roles|playbooks|scripts|docs|config\.example|tests|skills|plugins)/[\w./-]*[\w/])",
    re.ASCII,
)
# The settings deepops no longer reads (roles/retired_settings): naming one there is not a
# read, and a document or config that names one is told what replaced it.
RETIRED_FILE = ROOT / "roles" / "retired_settings" / "vars" / "main.yml"
# What Ansible reads from the inventory directory alone (scripts/setup.sh starts a site
# config with them): config.example's copy of these is never read for a site.
INVENTORY_DIR = ("inventory", "group_vars", "host_vars")
# Read by Ansible itself or by tools outside the repository, not by our code.
READ_ELSEWHERE = {"ansible_user", "ansible_host", "ansible_python_interpreter", "ansible_become"}


def site_rev():
    """The revision of CONFIG to read (settings.site_rev), or None for its working tree."""
    return settings.site_rev(CONFIG)


def configs():
    """(label, Tree, private) for config.example and, when present, the site config: not the
    copy of config.example a new clone starts from (scripts/setup.sh), told by its inventory,
    the example's still, without a host. It is judged as the example, and no site."""
    out = [("config.example", settings.Tree(EXAMPLE, tracked_only=False), False)]
    if CONFIG.is_dir():
        site = settings.Tree(CONFIG, rev=site_rev(), tracked_only=False)
        inventory = site.text("inventory")
        copy = inventory == out[0][1].text("inventory") and not any(
            inventory_groups(inventory or "")[1].values()
        )
        if inventory is None or not copy:
            out.append(("config", site, True))
    return out


def known_paths(files):
    """Each of FILES (relative paths) and every directory holding one."""
    known = set()
    for rel in files:
        known.add(rel)
        known.update(str(parent) for parent in Path(rel).parents)
    return known


def documents():
    """(shown, text, site) for each Markdown page that names deepops' paths, settings
    and commands: deepops' own and the site config's (its admin and user guides hand out
    deepops' playbooks too; config.example's are deepops' own already). `site` is None
    for deepops' pages, else (the site's own paths, its inventory's words): a site page
    also names its own files (its docs/) and hosts (-l <node>). A site page is private."""
    for doc in tracked("*.md"):
        if doc.is_file():
            yield str(doc.relative_to(ROOT)), doc.read_text(errors="ignore"), None
    for _, tree, private in configs():
        if not private:
            continue
        files = tree.files()
        site = (known_paths(files), set(re.findall(r"[A-Za-z0-9_.-]+", tree.text("inventory") or "")))
        for rel in files:
            text = tree.text(rel) if rel.endswith(".md") else None
            if text is not None:
                yield f"config/{rel}", text, site


def found(check, shown, number, what, site):
    """One problem line; a site page shows only where (config/ is private)."""
    return f"{check}: {shown}:{number}" + ("" if site else f": {what}")


class Fixes:
    """Line edits to files, applied bottom-up so earlier line numbers stay valid."""

    def __init__(self):
        self.edits = {}
        self.removals = set()

    def add(self, path, first, last, lines):
        self.edits.setdefault(Path(path), []).append((first, last, lines))

    def remove(self, path):
        self.removals.add(Path(path))

    def apply(self):
        for path, edits in self.edits.items():
            text = path.read_text().splitlines()
            for first, last, lines in sorted(edits, reverse=True):
                text[first - 1 : last] = lines
            path.write_text("\n".join(text) + "\n")
        for path in self.removals:
            path.unlink()
        return sorted(set(self.edits) | self.removals)


def where(label, rel, entry, private):
    return f"{label}/{rel}:{entry.line}" + ("" if private else f": {entry.name}")


def check_commented(fix=None):
    owners = settings.owners()
    tree = settings.Tree(EXAMPLE, tracked_only=False)
    problems = []
    for src in settings.Config(tree).sources:
        for e in (e for e in src.entries if not e.active):
            owner = owners.get(e.name)
            at = where("config.example", src.rel, e, False)
            if owner is not None and owner.value is settings.AMBIGUOUS:
                continue
            if e.value is settings.MISSING:
                problems.append(f"commented: {at}: the commented value is not YAML")
            elif e.example:
                if owner is not None and e.value == owner.value:
                    problems.append(f"commented: {at}: shows its default, so it is no example; drop the mark")
            elif owner is None:
                problems.append(
                    f"commented: {at}: has no default, so the value is an example: mark it # example"
                )
            elif e.value != owner.value:
                problems.append(
                    f"commented: {at}: shows {settings.show(e.value)}, its default ({owner.paths[0]}) "
                    f"is {settings.show(owner.value)}: show the default, or mark a site's value # example"
                )
                if fix is not None:
                    fix.add(EXAMPLE / src.rel, e.line, e.end, commented(e.name, owner.value))
    return problems


def commented(name, value):
    """NAME: VALUE as commented lines, the way config.example shows a default."""
    return ["#" + line for line in settings.dump({name: value}, block=True).splitlines()]


def check_redundant(fix=None):
    owners = settings.owners()
    problems = []
    for label, tree, private in configs():
        config = settings.Config(tree)
        same, unused = settings.redundant(config, owners)
        base = EXAMPLE if label == "config.example" else CONFIG
        for kind, found in (("redundant", same), ("unused", unused)):
            for src, e in found:
                if e.pinned:
                    continue
                why = (
                    "equals what it would be without it" if kind == "redundant"
                    else "is overridden on every host it applies to"
                )  # fmt: skip
                hint = "comment it out" if label == "config.example" else "delete it, or say why in # site:"
                problems.append(f"{kind}: {where(label, src.rel, e, private)}: {why}; {hint}")
                if fix is not None and tree.rev is None:
                    lines = (tree.text(src.rel) or "").splitlines()[e.line - 1 : e.end]
                    new = (
                        ["#" + line if line else line for line in lines] if label == "config.example" else []
                    )
                    fix.add(base / src.rel, e.line, e.end, new)
    return problems


def retired():
    """{retired name: what replaces it}."""
    return settings.load(RETIRED_FILE.read_text())["retired_settings"]


def read_words():
    """Every identifier our code, the example config and Kubespray contain, or None
    when Kubespray is not checked out."""
    words = set()
    for path in tracked("roles", "playbooks", "plugins", "scripts", "config.example"):
        if path.is_file() and "galaxy" not in path.parts and path != RETIRED_FILE:
            words.update(re.findall(r"[a-z_][a-z0-9_]*", path.read_text(errors="ignore")))
    kubespray = ROOT / "submodules" / "kubespray"
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    k8s = subprocess.run(
        ["git", "grep", "-h", "-o", "-E", r"[a-z_][a-z0-9_]*", "--", "roles", "playbooks", "inventory"],
        cwd=kubespray, capture_output=True, text=True, errors="replace", env=clean,
    )  # fmt: skip
    if not (kubespray / "cluster.yml").is_file() or k8s.returncode != 0:
        return None
    return words | set(k8s.stdout.split())


# A setting a page tells the reader to set, the first cell of a table row, and a setting
# line of a YAML code block (```yaml: a page shows settings as YAML).
SETTING = re.compile(r"`([a-z][a-z0-9]*_[a-z0-9_]+): [^`]+`")
TABLE_NAME = re.compile(r"^\|\s*`([a-z][a-z0-9]*_[a-z0-9_]+)`")
PROSE_SETTING = re.compile(r"^([a-z][a-z0-9]*_[a-z0-9_]+): \S.*$")
BLOCK_SETTING = re.compile(r"^\s*#?\s?([a-z][a-z0-9]*_[a-z0-9_]+): ")


def doc_settings(text):
    """(line number, setting name) for every setting a page names."""
    fence = None  # the open code block's language
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fence = None if fence is not None else line.lstrip()[3:].strip().lower()
            continue
        if fence is not None:
            if fence not in ("yaml", "yml"):
                continue
            names = BLOCK_SETTING.findall(line)
        elif line.startswith("|"):
            names = TABLE_NAME.findall(line)
        else:  # inline `name: value`, or a line that is nothing but one
            names = SETTING.findall(line) or PROSE_SETTING.findall(line)
        for name in names:
            yield number, name


def check_doc_vars():
    words = read_words()
    if words is None:
        return ["doc-vars: submodules/kubespray is not checked out (git submodule update --init)"]
    gone, problems = retired(), []
    for shown, text, site in documents():
        for number, name in doc_settings(text):
            if name in gone:
                problems.append(
                    found("doc-vars", shown, number, f"{name} is retired: set {gone[name]} instead", site)
                )
            elif name not in words:
                problems.append(found("doc-vars", shown, number, f"nothing reads {name}", site))
    return problems


def check_dead():
    sources = []
    for path in tracked("roles", "playbooks", "plugins", "scripts", "config.example"):
        # A role's templates are read whatever their suffix (a .tok, a .service).
        if (
            (
                path.suffix in (".yml", ".yaml", ".j2", ".py", ".sh", ".lua", ".cfg", ".conf", "")
                or "templates" in path.parts
            )
            and path.is_file()
            and path != RETIRED_FILE
        ):
            sources.append((path, path.read_text(errors="ignore")))
    # Kubespray reads many config.example settings. Without its checkout every one of
    # them would read as dead, so a missing submodule is a failure of its own.
    kubespray = ROOT / "submodules" / "kubespray"
    if not (kubespray / "cluster.yml").is_file():
        return ["dead: submodules/kubespray is not checked out (git submodule update --init)"]
    # A commit hook sets GIT_DIR, GIT_INDEX_FILE and friends for this repository;
    # inherited, they would make git grep read our index inside the submodule.
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    k8s = subprocess.run(
        ["git", "grep", "-h", "-o", "-E", r"[a-z_][a-z0-9_]*", "--", "roles", "playbooks", "inventory"],
        cwd=kubespray,
        capture_output=True,
        text=True,
        errors="replace",
        env=clean,
    )
    if k8s.returncode != 0:
        return [f"dead: cannot read Kubespray's variables: {k8s.stderr.strip() or 'git grep found nothing'}"]
    k8s_words = set(k8s.stdout.split())
    problems = []
    # (key, report as, private, {name: line}, text): the config files and role defaults
    # whose names must be read, each also a source for the others.
    named = []
    # Kubespray reads a site's settings only where the site runs it.
    kubernetes = {
        label: label == "config.example" or bool(group_hosts(tree.text("inventory") or "", "k8s_cluster"))
        for label, tree, _ in configs()
    }
    for label, tree, private in configs():
        idle = idle_vars(tree) if private else {}
        problems += [f"dead: {label}/{rel}: {why}" for rel, why in sorted(idle.items())]
        for src in settings.Config(tree).sources:
            if src.rel in idle:  # the whole file is reported above
                continue
            found = {}
            for e in src.entries:
                found.setdefault(e.name, e.line)
            key = f"{label}/{src.rel}"
            named.append((key, key, private, found, tree.text(src.rel) or "", kubernetes[label]))
    for path in tracked("roles/*/defaults/main.yml"):
        text = path.read_text()
        found = {e.name: e.line for e in settings.entries(text) if e.active}
        named.append((str(path), str(path.relative_to(ROOT)), False, found, text, True))
    keys = {key for key, *_ in named}
    texts = [(key, text) for key, _, _, _, text, _ in named]
    texts += [(str(path), text) for path, text in sources if source_key(path) not in keys]
    # The site's own templates and files (files/slurm/*.conf, ...) read its settings too.
    for label, tree, _ in configs():
        if label == "config":
            texts += [
                (f"config/{rel}", tree.text(rel) or "") for rel in tree.files() if f"config/{rel}" not in keys
            ]
    # {word: the keys of the texts it stands in as a whole word}: a name made only of word
    # characters is read where it is one (a regex per name over every text took a minute).
    where = {}
    for k, text in texts:
        for word in set(WORD.findall(text)):
            where.setdefault(word, set()).add(k)
    for key, shown, private, found, own, k8s in named:
        # Its own definition does not count, but another value in the same file that
        # templates it does (the part after "name:").
        rest = "\n".join(re.sub(r"^#?[A-Za-z_]\w*:", "", raw) for raw in own.splitlines())
        rest_words = set(WORD.findall(rest))
        for name, line in found.items():
            if name in READ_ELSEWHERE or (k8s and name in k8s_words):
                continue
            # Another config is no reader: config.example shows a setting, it does not read
            # the site's, and the site's copy does not read the example's.
            if WORD.fullmatch(name):
                if name in rest_words or any(
                    k != key and config_of(k) in (None, config_of(key)) for k in where.get(name, ())
                ):
                    continue
            else:
                pattern = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
                readers = (text for k, text in texts if k != key and config_of(k) in (None, config_of(key)))
                if pattern.search(rest) or any(pattern.search(text) for text in readers):
                    continue
            problems.append(
                f"dead: {shown}:{line}" + (": nothing reads it" if private else f": nothing reads {name}")
            )
    return problems


def idle_vars(tree):
    """{file: why} for TREE's group_vars of a group without hosts and host_vars of a host
    outside its inventory: Ansible applies them to no host, so every value in them is read
    by nothing the site runs (a Slurm-only site's Kubernetes group_vars). Only the site
    config: config.example's inventory lists its hosts commented out."""
    inventory = tree.text("inventory") or ""
    _, hosts, _ = inventory_groups(inventory)
    everyone = set().union(*hosts.values())
    idle = {}
    for rel, (kind, name) in settings.var_files(tree.files()).items():  # Ansible's own rule
        if kind == "group" and name != "all" and not group_hosts(inventory, name):
            idle[rel] = f"group {name} has no hosts in the inventory"
        elif kind == "host" and name not in everyone:
            idle[rel] = f"host {name} is not in the inventory"
    return idle


def config_of(key):
    """Which config a key of check_dead's files belongs to: config.example, config or None."""
    if key.startswith("config.example/") or key.startswith(f"{EXAMPLE}/"):
        return "config.example"
    return "config" if key.startswith("config/") else None


def source_key(path):
    """PATH's key among the named files: config.example/<rel> for the example, else itself."""
    return f"config.example/{path.relative_to(EXAMPLE)}" if EXAMPLE in path.parents else str(path)


# Paths a document or a code comment names that are not this repository's, and why
# (doc-paths); a path under one of them is not either.
NOT_OURS = {
    "docs/sidebar/md5sum.txt": "NVIDIA's download site",
    "docs/news": "a docs site's notices (scripts/docs/site)",
    "docs/news/posts": "a docs site's notices (scripts/docs/site)",
    "docs/policy": "a docs site's rules pages (scripts/docs/site)",
    "roles/docker-rootless": "retired (roles/retired_settings)",
    "roles/galaxy": "where Galaxy installs roles, git-ignored (roles/requirements.yml)",
}


def not_ours(path):
    """Whether PATH is another repository's (NOT_OURS names it, or a directory above it)."""
    parts = path.rstrip("/").split("/")
    return any("/".join(parts[:n]) in NOT_OURS for n in range(1, len(parts) + 1))


# A file named by its place in a role: "tasks/x.yml" in the role's own comments, or after the
# role's name ("roles/x tasks/y.yml"). One a wildcard or a template follows is no file's name.
IN_ROLE = re.compile(
    r"(?:\broles/(?P<role>[\w-]+)[`'’s]*[\s,:(]+`?)?(?<![\w./{}<>*\[\]-])"
    r"(?P<path>(?:tasks|templates|files|vars|defaults|handlers|library)/[\w./-]*\w\.\w[\w-]*(?:\.\w+)*)"
    r"(?![\w/<{*-])",
    re.ASCII,
)
CODE = re.compile(r"\.(py|ya?ml|sh|j2|cfg|toml)$|^scripts/|/files/")
# A whole word (check_dead): a name made only of word characters stands where it is one.
WORD = re.compile(r"\w+")


def comment_lines(rel, text):
    """{line: text} of the comments of the code file REL, and in Python its docstrings."""
    lines = {}
    if rel.endswith(".py"):
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    lines[tok.start[0]] = tok.string
            tree = ast.parse(text)
        except (SyntaxError, tokenize.TokenError):
            return lines
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and body:
                doc = body[0]
                if (
                    isinstance(doc, ast.Expr)
                    and isinstance(doc.value, ast.Constant)
                    and isinstance(doc.value.value, str)
                ):
                    for i, line in enumerate(doc.value.value.splitlines()):
                        lines[doc.lineno + i] = lines.get(doc.lineno + i, "") + " " + line
    else:
        for number, line in enumerate(text.splitlines(), 1):
            comment = re.search(r"(?:^|\s)#(.*)$", line)
            if comment:
                lines[number] = comment.group(1)
    return lines


def code_comments():
    """(shown, {line: text}) for each tracked code file: its comments and docstrings,
    where paths are named as in a page (plugins/filter/slurm_conf.py named a script that
    never existed, 2026-11-27)."""
    for path in tracked():
        rel = str(path.relative_to(ROOT))
        if not CODE.search(rel) or rel.endswith(".md") or path.is_symlink() or not path.is_file():
            continue
        try:
            lines = comment_lines(rel, path.read_text())
        except UnicodeDecodeError:
            continue
        if lines:
            yield rel, lines


def placeholder(path):
    """A path that stands for any (roles/ROLE/defaults, tests/x/test_y.py)."""
    return any(
        part in ("x", "y") or any(word.isupper() for word in re.split(r"[-_.]", part) if word.isalpha())
        for part in path.split("/")
    )


def gone_in_role(line, known, ends, own):
    """The files LINE names by their place in a role that are gone: of a named role, those it
    does not have; with OWN (a role's or a playbook's text), those no role has. A comment also
    speaks of another role's file ("the component's vars/main.yml"), so one that some role
    has is taken as there."""
    for m in IN_ROLE.finditer(line):
        role, path = m["role"], m["path"]
        if placeholder(path) or "..." in path or (role and placeholder(role)):
            continue
        if role and f"roles/{role}/{path}" not in known:
            yield f"roles/{role}/{path}"
        elif not role and own and path not in ends:
            yield path


def check_doc_paths():
    # A path counts when git tracks it (a file, or a directory holding tracked files):
    # a doc naming a file only this checkout has would pass here and fail in CI.
    known = known_paths(str(path.relative_to(ROOT)) for path in tracked())
    ends = {path.split("/", n)[-1] for path in known for n in range(1, path.count("/") + 1)}
    problems = []
    for shown, text, site in documents():
        for number, line in enumerate(text.splitlines(), 1):
            if not site:
                for path in gone_in_role(line, known, ends, True):
                    problems.append(found("doc-paths", shown, number, f"{path} does not exist", site))
            for path in PATH.findall(line):
                if any(c in path for c in "*<>{}") or path.endswith("/..."):
                    continue
                if (
                    path.rstrip("/") not in known
                    and not (site and path.rstrip("/") in site[0])
                    and not not_ours(path)
                ):
                    problems.append(found("doc-paths", shown, number, f"{path} does not exist", site))

    def module(path):
        # a Python module or one of its names, by path (plugins/action/systemd_unit,
        # tests/lib/in_tree.load)
        return f"{path}.py" in known or f"{path.rsplit('.', 1)[0]}.py" in known

    for shown, lines in code_comments():
        for number, line in sorted(lines.items()):
            for path in gone_in_role(line, known, ends, shown.startswith(("roles/", "playbooks/"))):
                problems.append(found("doc-paths", shown, number, f"{path} does not exist", None))
            for path in PATH.findall(line):
                path = path.rstrip("/")
                if any(c in path for c in "*<>{}") or "..." in path or placeholder(path):
                    continue
                if path not in known and not not_ours(path) and not module(path):
                    problems.append(found("doc-paths", shown, number, f"{path} does not exist", None))
    return problems


def example_groups():
    """(groups, {group: its child groups}, every name) of config.example/inventory."""
    text = (EXAMPLE / "inventory").read_text()
    groups, _, children = inventory_groups(text)
    return groups, children, set(re.findall(r"[A-Za-z0-9_.-]+", text))


def inventory_groups(text):
    """(groups, {group: its own hosts}, {group: its child groups}) of an INI inventory;
    a [group:vars] section holds no hosts."""
    groups, hosts, children, section = set(), {}, {}, None
    for line in text.splitlines():
        header = re.match(r"^\[([^\]:]+)(?::(\w+))?\]", line)
        if header:
            name, kind = header.groups()
            groups.add(name)
            hosts.setdefault(name, set())
            children.setdefault(name, set())
            section = {None: hosts, "children": children}.get(kind), name
        elif section and section[0] is not None and line.strip() and not line.lstrip().startswith(("#", ";")):
            entry = line.split()[0]
            # A host pattern (node[01:28]) is the hosts Ansible's INI inventory makes of it.
            section[0][section[1]].update(expand_hostname_range(entry) if detect_range(entry) else [entry])
    return groups, hosts, children


def group_hosts(text, group):
    """The hosts GROUP of the INI inventory TEXT holds, its child groups' included."""
    _, hosts, children = inventory_groups(text)
    found, todo, seen = set(), [group], set()
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            found |= hosts.get(name, set())
            todo.extend(children.get(name, ()))
    return found


def play_targets(playbook):
    """The group each play of PLAYBOOK targets (a hostlist default counts as the group)."""
    data = settings.load(playbook.read_text()) or []
    hosts = [play.get("hosts") for play in data if isinstance(play, dict) and "hosts" in play]
    return [
        re.search(r"default\('([^']+)'\)", str(h)).group(1) if "default(" in str(h) else str(h) for h in hosts
    ]


def check_doc_limits():
    groups, children, names = example_groups()

    def reach(group, seen=None):
        seen = {group} if seen is None else seen
        for child in children.get(group, ()):
            if child not in seen:
                seen.add(child)
                reach(child, seen)
        return seen

    problems = []
    command = re.compile(r"ansible-playbook\b[^\n`]*")
    for shown, text, site in documents():
        hosts = names | site[1] if site else names
        for number, line in enumerate(text.splitlines(), 1):
            for cmd in command.findall(line):
                limit = re.search(r"(?:-l|--limit)[ =](\S+)", cmd)
                playbook = re.search(r"(playbooks/[\w./-]+\.ya?ml)", cmd)
                if not limit or not playbook or "hostlist" in cmd or not (ROOT / playbook.group(1)).is_file():
                    continue
                targets = play_targets(ROOT / playbook.group(1))
                if not targets:  # a playbook of imports: each imported play checks its own
                    continue
                for name in re.split(r"[,:]", limit.group(1).strip("'\"")):
                    name = name.lstrip("!&")
                    if not name or re.search(r"[<>{}$*]", name) or name == "localhost":
                        continue
                    if name not in hosts:
                        why = f"-l {name}: the inventory has no such group or host"
                        problems.append(found("doc-limits", shown, number, why, site))
                    elif name in groups and not any(
                        t == "all" or t not in groups or reach(name) & reach(t) for t in targets
                    ):
                        why = f"-l {name}: outside {playbook.group(1)}'s hosts ({', '.join(targets)})"
                        problems.append(found("doc-limits", shown, number, why, site))
    return problems


# A command a document runs on a node over ansible (ad hoc -a) or ssh, and the GPU
# tools in it that need the devices (dcgmi talks to its daemon and needs none).
REMOTE_COMMAND = re.compile(r"\bansible\b[^`\n]*?\s-a\s[^`\n]*|\bssh\s[^`\n|]*")
GPU_TOOL = re.compile(r"\b(nvidia-smi|nvidia-mig-parted)\b")


# A Markdown link's target and section: [text](page.md#heading) or [text](#heading).
LINK = re.compile(r"\]\(([^)\s#]*)#([^)\s]+)\)")
FENCE = re.compile(r"^\s*(```|~~~)")


def slugs(text):
    """The anchors GitHub gives TEXT's headings (lower case, punctuation dropped, spaces as
    hyphens, -1, -2 for repeats) and the explicit ones (<a id/name="...">, and a heading's
    own as a docs site sets it: ## Title { #id })."""
    found, seen, fenced = set(), {}, False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading:
            found.update(re.findall(r"\{\s*#([\w-]+)\s*\}\s*$", heading.group(1)))
            title = re.sub(r"`|\*\*|__|\[([^\]]*)\]\([^)]*\)", r"\1", heading.group(1))
            slug = re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-")
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            found.add(slug if count == 0 else f"{slug}-{count}")
        found.update(re.findall(r"<a\s+(?:id|name)=[\"']([^\"']+)[\"']", line))
    return found


def check_doc_anchors():
    pages = {shown: (text, site) for shown, text, site in documents()}
    anchors = {shown: slugs(text) for shown, (text, _) in pages.items()}
    problems = []
    for shown, (text, site) in pages.items():
        fenced = False
        for number, line in enumerate(text.splitlines(), 1):
            if FENCE.match(line):
                fenced = not fenced
                continue
            if fenced:
                continue
            for target, section in LINK.findall(line):
                if "://" in target:
                    continue
                page = os.path.normpath(os.path.join(os.path.dirname(shown), target)) if target else shown
                if page in anchors and section.lower() not in anchors[page]:
                    problems.append(
                        found("doc-anchors", shown, number, f"{page} has no section #{section}", site)
                    )
    return problems


# How many consecutive text lines a repeat must span to count.
DOC_REPEAT = 8


def repeats(text):
    """(line, earlier line) of the first run of DOC_REPEAT non-blank lines outside code
    blocks that TEXT already held, not overlapping it; None when there is none."""
    lines, fenced = [], False
    for number, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced and line.strip():
            lines.append((number, line.rstrip()))
    seen = {}
    for k in range(len(lines) - DOC_REPEAT + 1):
        run = tuple(line for _, line in lines[k : k + DOC_REPEAT])
        first = seen.setdefault(run, k)
        if k - first >= DOC_REPEAT:
            return lines[k][0], lines[first][0]
    return None


def check_doc_repeats():
    problems = []
    for shown, text, site in documents():
        hit = repeats(text)
        if hit:
            problems.append(found("doc-repeats", shown, hit[0], f"repeats lines from {hit[1]} on", site))
    return problems


def check_doc_gpu():
    problems = []
    for shown, text, site in documents():
        for number, line in enumerate(text.splitlines(), 1):
            for cmd in REMOTE_COMMAND.findall(line):
                if GPU_TOOL.search(cmd) and "systemd-run" not in cmd:
                    why = "runs a GPU tool over ssh, where the GPUs are hidden: wrap it in systemd-run"
                    problems.append(found("doc-gpu", shown, number, why, site))
    return problems


def check_retired():
    """A config that still sets a retired setting stops every deploy at the
    retired_settings role: the change that retires a setting fixes the configs too."""
    gone, problems = retired(), []
    for label, tree, _ in configs():
        for src in settings.Config(tree).sources:
            for e in src.entries:
                if e.active and e.name in gone:
                    problems.append(
                        f"retired: {label}/{src.rel}:{e.line}: {e.name} is retired: set {gone[e.name]} instead"
                    )
    return problems


def check_layers():
    """No config sets deepops' layer X_defaults where the roles give the site X over it."""
    names = settings.owners()
    layers = {
        n: n.removesuffix("_defaults")
        for n in names
        if n.endswith("_defaults") and n.removesuffix("_defaults") in names
    }
    problems = []
    for label, tree, private in configs():
        for src in settings.Config(tree).sources:
            for e in src.entries:
                if e.active and e.name in layers:
                    problems.append(
                        f"layers: {where(label, src.rel, e, private)}: {e.name} is deepops' layer, which this"
                        f" would replace whole: set {layers[e.name]}, which goes over it"
                    )
    return problems


# Paths retired with what replaces them: a config or doc still naming one points people
# at nothing.
RETIRED_PATHS = {
    "/sw/docs": "the user docs site (cluster_info.docs_url)",
    "config/docs": "the user docs site (cluster_info.docs_url)",
}


def check_retired_paths():
    """No config file or doc names a retired path (RETIRED_PATHS)."""
    problems = []
    for label, tree, _ in configs():
        for path in sorted(p for p in Path(tree.root).rglob("*") if p.is_file() and ".git" not in p.parts):
            if path.suffix not in ("", ".yml", ".yaml", ".md", ".j2", ".txt"):
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if "cluster_tools_retired_shared_dirs" in line:
                    continue  # the setting that removes them names them
                for old, new in RETIRED_PATHS.items():
                    if old in line:
                        problems.append(
                            f"retired-paths: {label}/{path.relative_to(tree.root)}:{number}: {old} is gone: {new}"
                        )
    return problems


REGISTRY_FILE = ROOT / "roles" / "deploy_defaults" / "vars" / "main.yml"


def check_removals():
    """deepops_component_removals may name only components with removal: explicit in
    the registry; any other name fails every deploy (plugins/filter/components.py). A
    config that names one before the code defining it lands breaks deploys at once."""
    registry = settings.load(REGISTRY_FILE.read_text())["deepops_component_registry"]
    explicit = {name for name, c in registry.items() if (c or {}).get("removal") == "explicit"}
    problems = []
    for label, tree, _ in configs():
        for src in settings.Config(tree).sources:
            for e in src.entries:
                if e.active and e.name == "deepops_component_removals" and isinstance(e.value, list):
                    problems += [
                        f"removals: {label}/{src.rel}:{e.line}: {name} is not a component with removal: explicit"
                        for name in e.value
                        if name not in explicit
                    ]
    return problems


# Who asks where a component is (component_hosts, plugins/filter/components.py): the
# components a role names outright, and the exporters Prometheus reads one by one.
ASKED = re.compile(r"component_hosts\(groups, '([a-z0-9_]+)'")
EXPORTERS_FILE = "roles/prometheus_paths/defaults/main.yml"
KINDS = ("slurm-cluster", "k8s_cluster", "server-cluster")


def asked_components():
    """The components one host asks about on another (ASKED, EXPORTERS_FILE)."""
    tree = settings.Tree(ROOT)
    out = {name for rel in tree.files("roles") for name in ASKED.findall(tree.text(rel) or "")}
    exporters = settings.load(tree.text(EXPORTERS_FILE))["prometheus_exporters"]
    return out | {e["component"] for e in exporters}


def check_switches():
    """A host that asks where a component is (component_hosts) reads its switches as its
    own settings have them, so one set on a single host answers differently everywhere
    else: such a switch is every host's of that kind of cluster, and the rule's group
    says where the component goes."""
    import component_expected as ce

    registry = settings.load(REGISTRY_FILE.read_text())["deepops_component_registry"]
    owner_map = settings.owners()
    asked = sorted(asked_components() & set(registry))
    problems = []
    for label, tree, _ in configs():
        config = settings.Config(tree)
        values = {h: ce.Values.of(config, h, owner_map) for h in sorted(config.hosts)}
        for name in asked:
            for rule in (registry[name] or {}).get("rules") or []:
                holders = set(config.group_hosts.get(rule["group"], ()))
                kinds = [k for k in KINDS if holders & set(config.group_hosts.get(k, ()))]
                members = sorted({h for k in kinds for h in config.group_hosts[k]}, key=config.host_key)
                on = {h: str(ce.value(rule["switch"], values[h])) for h in members}
                if len(set(on.values())) < 2:
                    continue
                common = max(sorted(set(on.values())), key=list(on.values()).count)
                odd = ", ".join(h for h in members if on[h] != common)
                problems.append(
                    f"switches: {label}: {rule['switch']} ({name} on {rule['group']}) differs on {odd}: "
                    "other hosts ask where it is and read their own; set it for the whole cluster"
                )
    return problems


def check_homes():
    """Accounts a directory serves need one host that makes the homes (roles/people, on
    the account source): no client makes one at login, so a person added to the roster
    would have none."""
    import component_expected as ce

    owner_map, problems = settings.owners(), []
    for label, tree, _ in configs():
        config = settings.Config(tree)
        values = [ce.Values.of(config, h, owner_map) for h in sorted(config.hosts)]
        served = {str(ce.value("{{ directory_service }}", v)) for v in values} - {"none"}
        if served and not any(ce.value("{{ people_manage_accounts | bool }}", v) for v in values):
            problems.append(
                f"homes: {label}: accounts come from {', '.join(sorted(served))}, but no host makes the "
                "homes: set people_manage_accounts on the account source (docs/deepops/accounts.md)"
            )
    return problems


def check_shadow():
    problems = []
    for label, tree, _ in configs():
        for kind in ("group_vars", "host_vars"):
            listing = tree.entries(kind)
            entries = {}
            for name, is_dir in sorted(listing.items()):
                if name.startswith(".") or name.endswith("~"):
                    continue  # no one's vars (settings.var_files)
                entries.setdefault(settings.var_entity(name), []).append(name + ("/" if is_dir else ""))
            for stem, found in entries.items():
                if len(found) > 1:
                    where = f"{label}/{kind}"
                    problems.append(
                        f"shadow: {where}: {', '.join(found)} hold {stem}'s variables twice; "
                        "Ansible reads only one, so keep one"
                    )
    return problems


def check_duplicates():
    problems = []
    for label, tree, private in configs():
        for rel in settings.var_files(tree.files()):
            for number, key in settings.duplicate_keys(tree.text(rel)):
                problems.append(
                    found(
                        "duplicates",
                        f"{label}/{rel}",
                        number,
                        f"{key} is set again here; Ansible drops the first",
                        private,
                    )
                )
    return problems


def check_vaulted():
    problems = []
    for label, tree, private in configs():
        for rel in settings.var_files(tree.files()):
            if (tree.text(rel) or "").lstrip().startswith("$ANSIBLE_VAULT"):
                problems.append(
                    found(
                        "vaulted",
                        f"{label}/{rel}",
                        1,
                        "encrypted whole, its settings unseen by every reader of the config: vault each value inline",
                        private,
                    )
                )
    return problems


# A proxy URL with a user and password (http://user:pass@proxy) in proxy_env reaches every
# task that uses it through `environment:`, which Ansible puts on the module's command
# line, readable in ps by every user of the host.
def reads_vars(expression):
    """Whether EXPRESSION (one of settings.evaluated()) reads Ansible's magic variable `vars`, this host's or
    another's (hostvars[h].vars). It is empty here (kept_variables.py) and gone in ansible-core
    2.24. The lookup of that name is another thing: it gives a variable by a name worked out."""
    if "vars" not in expression:
        return False
    if not expression.startswith(("{{", "{%")):
        expression = f"{{{{ {expression} }}}}"
    body = expression[2:-2].strip("+-")
    if expression.startswith("{%"):  # read by its words: it is no whole template
        return re.search(r"(?<![\w.'\"])vars\b(?!\s*=)|hostvars\b.*(\.|['\"])vars\b", body) is not None
    nodes, tree = jinja2.nodes, settings.JINJA_ENV.parse(f"{{{{ {body} }}}}")

    def is_vars(node):
        return isinstance(node, nodes.Const) and node.value == "vars"

    def of_a_host(node):
        return any(n.name == "hostvars" for n in tree_names(node))

    def tree_names(node):
        return [node] if isinstance(node, nodes.Name) else node.find_all(nodes.Name)

    if any(n.name == "vars" for n in tree.find_all(nodes.Name)):
        return True
    if any(n.attr == "vars" and of_a_host(n.node) for n in tree.find_all(nodes.Getattr)):
        return True
    if any(is_vars(n.arg) and of_a_host(n.node) for n in tree.find_all(nodes.Getitem)):
        return True
    for call in (*tree.find_all(nodes.Call), *tree.find_all(nodes.Filter)):
        named = getattr(call.node, "name", "") if isinstance(call, nodes.Call) else ""
        looked_up = named in ("lookup", "query", "q")
        passed = [*call.args[looked_up:], *(k.value for k in call.kwargs)]
        if (looked_up or of_a_host(call)) and any(
            is_vars(n) for a in passed for n in (a, *a.find_all(nodes.Const))
        ):
            return True
    return False


def check_magic_vars():
    """A setting that reads Ansible's magic variable vars (reads_vars)."""
    problems = []
    for label, tree, private in configs():
        for rel in tree.files():
            text = tree.text(rel) or ""
            if "vars" not in text:
                continue
            if rel.endswith((".yml", ".yaml")):
                expressions = settings.evaluated(settings.load(text))
            else:
                expressions = settings.JINJA.findall(text) if rel.endswith(".j2") or "/" not in rel else []
            for expression in filter(reads_vars, expressions):
                line = text[: max(text.find(expression), 0)].count("\n") + 1
                why = "`vars` is empty; a variable by a name worked out is lookup('vars', NAME)"
                problems.append(found("magic-vars", f"{label}/{rel}", line, why, private))
    return problems


PROXY_CREDENTIALS = re.compile(r"(?i)proxy[^#\n]*://[^/\s'\"@]+@")


def check_proxy_credentials():
    problems = []
    for label, tree, private in configs():
        for rel in tree.files():
            if rel.split("/", 1)[0] not in ("group_vars", "host_vars"):
                continue
            for number, line in enumerate((tree.text(rel) or "").splitlines(), 1):
                if not line.lstrip().startswith("#") and PROXY_CREDENTIALS.search(line):
                    problems.append(
                        found(
                            "proxy-credentials",
                            f"{label}/{rel}",
                            number,
                            "a proxy URL holds credentials, which `environment:` puts on every "
                            "task's command line; use a proxy that needs none",
                            private,
                        )
                    )
    return problems


# A Slack mention of everyone in a channel, as a message's text writes it.
BROADCAST = re.compile(r"<!(?:channel|here|everyone)\b")


def check_broadcast():
    problems = []
    for label, tree, private in configs():
        for rel in tree.files():
            if rel.split("/", 1)[0] not in ("group_vars", "host_vars"):
                continue
            for number, line in enumerate((tree.text(rel) or "").splitlines(), 1):
                if not line.lstrip().startswith("#") and BROADCAST.search(line):
                    problems.append(
                        found(
                            "broadcast",
                            f"{label}/{rel}",
                            number,
                            "a value mentions a whole channel; notices to the administrators "
                            "mention their group (slack_admin_group_id, roles/slack_defaults)",
                            private,
                        )
                    )
    return problems


# A use of Ansible's groups: groups[NAME], groups.get(NAME), or every group's hosts
# (map('extract', groups), groups.values()).
GROUPS_USE = re.compile(r"""\bgroups(\[|\.get\(|\.values\(\))|extract', *groups\b""")
# A membership test: `x in groups[...]`, `x not in groups[...]`, never a for loop's `in`.
MEMBERSHIP = re.compile(r"(?<![\w.])(?:not )?in \(?$")
FOR_IN = re.compile(r"\bfor [\w, ]+ in \(?$")


def lists_a_group(line):
    """Whether LINE makes a list of hosts from groups itself. A membership test does not:
    an image is a member of its nodes' groups."""
    return any(
        FOR_IN.search(line[: m.start()]) or not MEMBERSHIP.search(line[: m.start()])
        for m in GROUPS_USE.finditer(line)
    )


def check_machines():
    problems = []
    for label, tree, private in configs():
        for rel in tree.files():
            if rel.split("/", 1)[0] not in ("group_vars", "host_vars"):
                continue
            for number, line in enumerate((tree.text(rel) or "").splitlines(), 1):
                if not line.lstrip().startswith("#") and lists_a_group(line):
                    what = "make a list of hosts with groups | machines(...)"
                    problems.append(found("machines", f"{label}/{rel}", number, what, private))
    return problems


# A setting a tool takes a Slack channel by: its ID is the recommended form (a rename then
# breaks nothing), and a #name is only warned of (ADVISORY). The channels by purpose keep
# their names for people to read (slack_channels) beside their IDs (slack_channel_ids).
CHANNEL_SETTINGS = ("slack_alert_channel",)
CHANNEL_NAME = re.compile(r"^\s*(%s):\s*['\"]?#" % "|".join(CHANNEL_SETTINGS))


def check_channel_ids():
    problems = []
    for label, tree, private in configs():
        files = [rel for rel in tree.files() if rel.split("/", 1)[0] in ("group_vars", "host_vars")]
        values = {rel: settings.load(tree.text(rel) or "") or {} for rel in settings.var_files(files)}
        ids = {role for v in values.values() for role in v.get("slack_channel_ids") or {}}
        for rel in files:
            lines = (tree.text(rel) or "").splitlines()
            lacking = sorted(set(values.get(rel, {}).get("slack_channels") or {}) - ids)
            if lacking:
                number = next((n for n, line in enumerate(lines, 1) if line.startswith("slack_channels:")), 1)
                problems.append(
                    found(
                        "channel-ids",
                        f"{label}/{rel}",
                        number,
                        f"slack_channels {', '.join(lacking)}: no ID in slack_channel_ids (C..., in the "
                        "channel's details in Slack), which a rename never breaks",
                        private,
                    )
                )
            for number, line in enumerate(lines, 1):
                found_ = CHANNEL_NAME.match(line)
                if found_:
                    problems.append(
                        found(
                            "channel-ids",
                            f"{label}/{rel}",
                            number,
                            f"{found_.group(1)} names a channel by #name; give its ID (C..., in the "
                            "channel's details in Slack), which a rename never breaks",
                            private,
                        )
                    )
    return problems


def check_cluster_names():
    """cluster_info's name and title in the one scheme every cluster's names follow
    (cluster_tools.site.names: <org>-cluster, '<Org> cluster'), from which the Korean name
    and the user docs' title are made; a name off it would show people a different name in
    each place."""
    problems = []
    for label, tree, private in configs():
        files = [rel for rel in tree.files() if rel.split("/", 1)[0] in ("group_vars", "host_vars")]
        for rel in settings.var_files(files):
            info = (settings.load(tree.text(rel) or "") or {}).get("cluster_info")
            if not isinstance(info, dict):
                continue
            try:
                cluster_site.names(str(info.get("name") or ""), str(info.get("title") or ""))
            except ValueError as err:
                lines = (tree.text(rel) or "").splitlines()
                number = next((n for n, line in enumerate(lines, 1) if line.startswith("cluster_info:")), 1)
                problems.append(found("cluster-names", f"{label}/{rel}", number, str(err), private))
    return problems


# Where a config lists QoS, each under one of these keys (in Slurm's files, lower case).
QOS_LISTS = {"qos", "preempt", "allowqos", "denyqos"}


def accounting_files(tree):
    """(path, spec) of each accounting file of a config's TREE: its accounts and QoS."""
    for rel in tree.files():
        if rel.startswith("files/slurm/") and rel.endswith((".yml", ".yaml")):
            spec = settings.load(tree.text(rel) or "")
            if isinstance(spec, dict) and "accounts" in spec and isinstance(spec.get("qos"), dict):
                yield rel, spec


def qos_ranks(tree):
    """{QoS: its place} by the accounting file of a config's TREE: by priority, the lowest
    first, then as the file lists them; a partition's own (its QOS=), which no job runs on,
    after them all. {} where the config has none."""
    declared, own = {}, set()
    for _, spec in accounting_files(tree):
        declared = spec["qos"]
    for rel in tree.files():
        if rel.startswith("group_vars/"):
            own |= set(re.findall(r"(?m)^[ -]*QOS: *(\w+)", tree.text(rel) or ""))
    ranked = plugin_modules.load("plugins/filter/accounts.py").qos_by_priority(declared)
    return {name: place for place, name in enumerate(sorted(ranked, key=lambda name: name in own))}


def qos_lists(node, key=""):
    """(line, names) of each list of QoS below the YAML NODE: a sequence, a comma-separated
    string, or the accounting file's mapping of them, whose own order is one as well."""
    if isinstance(node, yaml.MappingNode):
        if key == "qos":
            yield node.start_mark.line + 1, [k.value for k, _ in node.value]
        for k, v in node.value:
            yield from qos_lists(v, str(k.value).lower())
    elif isinstance(node, yaml.SequenceNode):
        if key in QOS_LISTS:
            yield node.start_mark.line + 1, [v.value for v in node.value if isinstance(v, yaml.ScalarNode)]
        for v in node.value:
            yield from qos_lists(v)
    elif isinstance(node, yaml.ScalarNode) and key in QOS_LISTS and "," in node.value:
        yield node.start_mark.line + 1, [name.strip() for name in node.value.split(",")]


def check_order():
    problems = []
    for label, tree, private in configs():
        ranks = qos_ranks(tree)
        for rel in tree.files() if ranks else ():
            if not rel.endswith((".yml", ".yaml")):
                continue
            for number, names in (
                at for node in settings.nodes(tree.text(rel) or "") for at in qos_lists(node)
            ):
                known = [name for name in names if name in ranks]
                if known != sorted(known, key=ranks.get):
                    want = ", ".join(sorted(known, key=ranks.get))
                    problems.append(
                        found("order", f"{label}/{rel}", number, f"QoS ascend by priority: {want}", private)
                    )
    return problems


QOS_OPTION = re.compile(r"--qos[= ]([A-Za-z][\w,-]*)")
QOS_PATTERN = re.compile(r"(?<![\w*/.-])([A-Za-z]\w*_)\*")


def check_qos_names():
    problems = []
    for label, tree, private in configs():
        policies = [
            (settings.load(tree.text(rel) or "") or {}).get("slurm_job_submit_policy") or {}
            for rel in tree.files()
            if rel.startswith("group_vars/")
        ]
        old = {name for policy in policies for name in policy.get("renamed_qos") or {}}
        known = {name for _, spec in accounting_files(tree) for name in spec["qos"]} - old
        for rel in tree.files() if known else ():
            if not (
                rel.endswith(".md")
                or (rel.startswith("files/") and rel.endswith((".sbatch", ".slurm", ".sh")))
            ):
                continue
            for number, line in enumerate((tree.text(rel) or "").splitlines(), 1):
                named = {name for m in QOS_OPTION.findall(line) for name in m.split(",") if name}
                gone = sorted(named - known) + [
                    f"{start}*"
                    for start in QOS_PATTERN.findall(line)
                    if any(n.startswith(start) for n in old) and not any(n.startswith(start) for n in known)
                ]
                if gone:
                    what = f"{', '.join(gone)}: no QoS of the site by that name (now)"
                    problems.append(found("qos-names", f"{label}/{rel}", number, what, private))
    return problems


CPU_JOB_LICENSE = re.compile(r"(?m)^[^#\n]*\bcpu_job_license: *[\"']?(\w+)")


def check_cpu_caps():
    problems = []
    for label, tree, private in configs():
        texts = [tree.text(rel) or "" for rel in tree.files() if rel.startswith("group_vars/")]
        marked = next((m[1] for m in map(CPU_JOB_LICENSE.search, texts) if m), None)
        for rel, spec in accounting_files(tree) if marked else ():
            for name, qos in spec["qos"].items():
                if "cpu" not in ((qos or {}).get("max_tres_per_user") or {}):
                    continue
                number = 1 + (tree.text(rel) or "").split(f"\n  {name}:")[0].count("\n") + 1
                what = f"QoS {name} caps a person's CPUs by cpu, the others by license/{marked}: write that"
                problems.append(found("cpu-caps", f"{label}/{rel}", number, what, private))
    return problems


# A config value naming a key of a mapping setting (`{{ cluster_info.dashboard_url }}`)
# the setting does not have: Ansible fails the task that renders it, on the hosts, at
# deploy time (a login banner that named a key moved elsewhere failed every node).
REFERENCE = re.compile(r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\b(?!\s*\()")
JINJA = settings.JINJA
QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")  # a path or a word in a template, not a reference


def mapping_keys(trees):
    """{setting: its keys} for each setting a role default or a config sets to a mapping."""
    keys = {}
    for path in tracked("roles/*/defaults/main.yml"):
        for name, value in (settings.load(path.read_text()) or {}).items():
            if isinstance(value, dict):
                keys.setdefault(name, set()).update(value)
    for tree in trees:
        for rel in settings.var_files(tree.files()):
            for name, value in (settings.load(tree.text(rel) or "") or {}).items():
                if isinstance(value, dict) and name in keys:
                    keys[name].update(value)
    return keys


def check_mapping_keys():
    trees = configs()
    keys = mapping_keys([tree for _, tree, _ in trees])
    problems = []
    for label, tree, private in trees:
        for rel in tree.files():
            if rel.split("/", 1)[0] not in ("group_vars", "host_vars"):
                continue
            for number, line in enumerate((tree.text(rel) or "").splitlines(), 1):
                for template in JINJA.findall(line):
                    for name, key in REFERENCE.findall(QUOTED.sub("''", template)):
                        if name in keys and key not in keys[name]:
                            problems.append(
                                found(
                                    "mapping-keys",
                                    f"{label}/{rel}",
                                    number,
                                    f"{name} has no key {key} (it has {', '.join(sorted(keys[name]))})",
                                    private,
                                )
                            )
    return problems


def role_closures():
    """{role: itself and every role its meta dependencies load, all the way down}."""
    deps = {}
    for path in tracked("roles/*/meta/main.yml"):
        role = Path(path).relative_to(ROOT).parts[1]  # a clone may lie below a roles/ of its own
        data = settings.load(Path(path).read_text()) or {}
        listed = data.get("dependencies") or [] if isinstance(data, dict) else []
        deps[role] = [d.get("role") if isinstance(d, dict) else d for d in listed]

    def walk(role, seen):
        for dep in deps.get(role, []):
            if isinstance(dep, str) and dep not in seen:
                seen.add(dep)
                walk(dep, seen)
        return seen

    return {role: walk(role, {role}) for role in deps}


# Where a role's own files read a setting: everything Ansible renders (a library's Python
# is handed values, never templates), and in them only what is evaluated: the templates'
# expressions and the conditions Ansible reads as bare expressions, never a message that
# names a setting.
ROLE_READ_DIRS = ("defaults", "vars", "tasks", "handlers", "templates", "meta")
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
evaluated_words = settings.evaluated_words


def role_words():
    """{role: every identifier its rendered files evaluate}."""
    words = {}
    for path in tracked("roles"):
        parts = Path(path).relative_to(ROOT).parts
        if len(parts) < 4 or parts[2] not in ROLE_READ_DIRS:
            continue
        try:
            text = Path(path).read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if path.suffix in (".yml", ".yaml") and parts[2] != "templates":
            try:
                found_words = evaluated_words(settings.load(text))
            except Exception:  # a file YAML cannot read is read as a template
                found_words = set(WORD.findall(" ".join(JINJA.findall(text))))
        else:
            found_words = set(WORD.findall(" ".join(JINJA.findall(text))))
        words.setdefault(parts[1], set()).update(found_words)
    return words


names_read = settings.names_read


def check_reach():
    owner_map = settings.owners()
    closures = role_closures()
    words = role_words()
    # Every deploy play's first role (tests/platforms): what it loads is everywhere.
    always = closures.get("deploy_defaults", set())
    problems = []
    for label, tree, private in configs():
        sets = {}
        for rel in settings.var_files(tree.files()):
            data = settings.load(tree.text(rel) or "") or {}
            if isinstance(data, dict):
                for name, value in data.items():
                    sets.setdefault(name, []).append((rel, value))

        def needs(name, seen):
            """The role defaults NAME's values read, through the config's own settings."""
            out = set()
            for _rel, value in sets.get(name, []):
                for ref in names_read(value) - seen:
                    seen.add(ref)
                    if ref in sets:
                        out |= needs(ref, seen)
                    elif ref in owner_map:
                        out.add(ref)
            return out

        for name, defs in sorted(sets.items()):
            if name not in owner_map:
                continue
            wanted = needs(name, {name})
            if not wanted:
                continue
            # The roles that read it (its owner when only playbooks do).
            readers = {r for r, held in words.items() if name in held} or owner_map[name].roles
            for role in sorted(readers):
                loaded = closures.get(role, {role}) | always
                for ref in sorted(wanted):
                    if owner_map[ref].roles & loaded:
                        continue
                    for rel, _value in defs:
                        line = next(
                            (
                                n
                                for n, text in enumerate((tree.text(rel) or "").splitlines(), 1)
                                if text.startswith(name + ":")
                            ),
                            1,
                        )
                        problems.append(
                            found(
                                "reach",
                                f"{label}/{rel}",
                                line,
                                f"{name} reads {ref} ({', '.join(sorted(owner_map[ref].roles))}), "
                                f"which roles/{role}, which reads it, does not load: depend on it there, "
                                f"or set the value without it",
                                private,
                            )
                        )
    return problems


def check_copies(fix=None):
    example = settings.Tree(EXAMPLE, tracked_only=False)
    problems = []
    for label, tree, private in configs():
        if not private:
            continue
        for rel in tree.files():
            if rel.split("/", 1)[0] not in INVENTORY_DIR and tree.text(rel) == example.text(rel):
                problems.append(
                    found(
                        "copies",
                        f"{label}/{rel}",
                        1,
                        "equals config.example's, the default; delete it",
                        private,
                    )
                )
                if fix is not None and tree.rev is None:
                    fix.remove(CONFIG / rel)
    return problems


# Every setting that is a size, by its name and the keys below it ("*": any key), and
# the form its reader takes (sizes.FORMS); "%" after the form: a share ("70%") is also
# taken. A figure a node or a measurement gives is no choice and is left out: a node's
# RealMemory (slurmd -C), a partition's DefMemPerCPU (its memory over its CPUs), the I/O
# model's measured rates (io_fairness), sysctls quoted from a tuning guide.
_SLICE = ("MemoryMax", "MemoryHigh", "MemorySwapMax", "IOReadBandwidthMax", "IOWriteBandwidthMax")
SIZE_SETTINGS = {
    **{
        f"{name}_max_memory": "docker"
        for name in (
            "alertmanager",
            "grafana",
            "prometheus",
            "nginx_docker_cache",
            "dcgm_exporter",
            "ipmi_exporter",
            "node_exporter",
            "standalone_container_registry",
        )
    },
    "container_service.*.memory": "docker",
    "docker_build_cache_max": "docker",
    "nhc_min_free_enough": "human_to_bytes",
    "package_mirror_throttle": "dnf",
    "docker_build_cache_reserved": "docker",
    "docker_log_opts.max-size": "docker",
    "nvidia_container_toolkit_docker_tuning.default-shm-size": "docker",
    "nvidia_container_toolkit_docker_tuning.default-ulimits.stack.Hard": "bytes",
    **{f"cluster_tools_user_slice_limits_defaults.{key}": "systemd" for key in _SLICE},
    **{f"cluster_tools_user_slice_limits.{key}": "systemd" for key in _SLICE},
    **{f"cluster_tools_user_slice_role_limits.*.{key}": "systemd" for key in _SLICE},
    "cluster_tools_system_reserve_defaults.memory": "systemd",
    "cluster_tools_system_reserve.memory": "systemd",
    "cluster_tools_system_reserve_defaults.disk": "human_to_bytes",
    "cluster_tools_system_reserve.disk": "human_to_bytes",
    **{
        f"coredump_settings.{key}": "systemd"
        for key in ("ProcessSizeMax", "ExternalSizeMax", "MaxUse", "KeepFree")
    },
    "disk_quota_scan_memory_high": "systemd",
    "scratch_space_purge_memory_high": "systemd",
    "journald_system_max_use": "systemd",
    "disk_quota_filesystems.*.block_hard": "quota",
    "disk_quota_filesystems.*.roles.*.block_hard": "quota",
    "disk_quota_projects.*.block_hard": "quota",
    "people.*.disk_quota.*.block_hard": "quota",
    "storage_scale_filesets.*.block_quota": "human_to_bytes",  # the role compares them so (size_bytes)
    "prometheus_retention_size": "prometheus",
    "galera_gcache_size": "galera",
    "rsyslog_client_queue_max_disk": "rsyslog",
    "rsyslog_server_file_max_size": "rsyslog",
    "log_search_queue_max_disk": "rsyslog",
    **{f"log_search_{name}": "victorialogs" for name in ("max_disk", "min_free_disk", "memory")},
    "shared_space_data_budget": "human_to_bytes",
    "job_scratch_size": "human_to_bytes%",
    "job_scratch_reserve": "human_to_bytes%",
    "pyxis_run_tmpfs_size": "kernel",
    "container_registry_ingress_size": "nginx",
    "container_registry_storage_size": "kubernetes",
    "slurm_node_policy.MemSpecLimit": "slurm",
    "slurm_db_buffer_pool_max_mib": "MiB",
    "nfs_server_dirty_background_bytes": "bytes",
    "nfs_server_dirty_bytes": "bytes",
    "io_sequential_bytes": "bytes",
    "ai_agent_rules_max_bytes": "bytes",
    "slurm_usage_report_fs_min_bytes_per_second": "bytes",
    "cuda_install_free_gib": "GiB",
    "hpcsdk_install_free_gib": "GiB",
    "maintenance_ready_free_gib": "GiB",
    "free_space_gib": "GiB",
    "local_tmp_person_gib": "GiB",
    "free_space_mib": "MiB",
}
# A size a disk, a GPU or an upstream fixes, kept as it is: on the value's line or the
# line above, "# as is: <whose figure>".
AS_IS = re.compile(r"#\s*as is:\s*\S")


def size_leaves(name, value):
    """(setting path, form, leaf value) of each size VALUE of setting NAME holds ("*" is
    any key of a mapping, or any item of a list)."""
    for pattern, form in SIZE_SETTINGS.items():
        first, *rest = pattern.split(".")
        if first != name:
            continue
        found = [((name,), value)]
        for part in rest:
            found = [
                (path + (str(k),), v)
                for path, node in found
                for k, v in (
                    node.items()
                    if isinstance(node, dict)
                    else enumerate(node)
                    if isinstance(node, list)
                    else ()
                )
                if part == "*" or str(k) == part
            ]
        for path, leaf in found:
            if not isinstance(leaf, (dict, list)) and leaf is not None:
                yield ".".join(path), form, leaf


def size_problems(name, value):
    """[(setting path, what is wrong)] of the sizes VALUE of setting NAME holds."""
    out = []
    for path, form, leaf in size_leaves(name, value):
        text = str(leaf).strip()
        if path.endswith("BandwidthMax") and text.split():
            text = text.split()[-1]  # "DEVICE SIZE": the device may be a template
        if "{{" in text or (form.endswith("%") and text.endswith("%")):
            continue  # a template is checked where its parts are set; a share is no size
        form = form.rstrip("%")
        for part in text.split(":") if path.endswith("block_quota") else [text]:
            out += [(path, p) for p in sizes.problems(part, form)]
    return out


def as_is(lines, first, last):
    """Whether LINES[first..last] (1-based), or the line above, mark a size # as is."""
    return any(AS_IS.search(line) for line in lines[max(first - 2, 0) : last])


def check_sizes():
    problems = []
    for label, tree, private in configs():
        for src in settings.Config(tree).sources:
            lines = (tree.text(src.rel) or "").splitlines()
            for e in src.entries:
                if e.value is settings.MISSING or as_is(lines, e.line, e.end):
                    continue
                for path, why in size_problems(e.name, e.value):
                    problems.append(found("sizes", f"{label}/{src.rel}", e.line, f"{path}: {why}", private))
        text = tree.text("people.yml") or ""
        roster, lines = settings.load(text) or {}, text.splitlines()
        for login, person in (roster.get("people") or {}).items() if isinstance(roster, dict) else ():
            found_at = size_problems("people", {login: person})
            if not found_at:
                continue
            first = next((n for n, line in enumerate(lines, 1) if line.strip().startswith(f"{login}:")), 1)
            indent = len(lines[first - 1]) - len(lines[first - 1].lstrip()) if lines else 0
            last = next(
                (n - 1 for n in range(first + 1, len(lines) + 1)
                 if lines[n - 1].strip() and len(lines[n - 1]) - len(lines[n - 1].lstrip()) <= indent),
                len(lines),
            )  # fmt: skip
            if not as_is(lines, first, last):
                problems += [
                    found("sizes", f"{label}/people.yml", first, f"{path}: {why}", private)
                    for path, why in found_at
                ]
    return problems


# A check that can fix takes a Fixes to collect its edits in.
FIXABLE = {"commented", "redundant", "copies"}
# A check whose findings are warnings: printed, never a failure (a recommended form).
ADVISORY = {"channel-ids"}
CHECKS = {
    "commented": check_commented,
    "redundant": check_redundant,
    "dead": check_dead,
    "doc-paths": check_doc_paths,
    "doc-vars": check_doc_vars,
    "doc-limits": check_doc_limits,
    "doc-anchors": check_doc_anchors,
    "doc-repeats": check_doc_repeats,
    "doc-gpu": check_doc_gpu,
    "duplicates": check_duplicates,
    "vaulted": check_vaulted,
    "proxy-credentials": check_proxy_credentials,
    "magic-vars": check_magic_vars,
    "broadcast": check_broadcast,
    "machines": check_machines,
    "mapping-keys": check_mapping_keys,
    "order": check_order,
    "cpu-caps": check_cpu_caps,
    "qos-names": check_qos_names,
    "reach": check_reach,
    "shadow": check_shadow,
    "copies": check_copies,
    "channel-ids": check_channel_ids,
    "cluster-names": check_cluster_names,
    "retired": check_retired,
    "layers": check_layers,
    "retired-paths": check_retired_paths,
    "removals": check_removals,
    "switches": check_switches,
    "homes": check_homes,
    "sizes": check_sizes,
}


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument(
        "--fix", action="store_true", help="write what the fixable checks can, then check again"
    )
    parser.add_argument(
        "checks", nargs="*", metavar="CHECK", help=f"some of: {', '.join(CHECKS)} (default: all)"
    )
    args = parser.parse_args(argv)
    unknown = [c for c in args.checks if c not in CHECKS]
    if unknown:
        parser.error(f"unknown check: {', '.join(unknown)}")
    return run(args.checks or list(CHECKS), Fixes() if args.fix else None)


def run(wanted, fix):
    """Run the WANTED checks; with FIX, apply what they can fix and run them again."""
    problems = [
        p for c in wanted if c not in ADVISORY for p in (CHECKS[c](fix) if c in FIXABLE else CHECKS[c]())
    ]
    if fix is not None:
        for path in fix.apply():
            print(f"fixed {path}", file=sys.stderr)
        return run(wanted, None)
    for p in (p for c in wanted if c in ADVISORY for p in CHECKS[c]()):
        print(f"warning: {p}", file=sys.stderr)
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
