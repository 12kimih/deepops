#!/usr/bin/env python3
"""What each setting resolves to on each host: the role default that owns it and the
config that overrides it. One model for config_lint and the deploy preview.

    settings.py diff [--from REV] [--config-from REV]   what a deploy would change, per host
    settings.py show HOST                               every setting HOST resolves, and where from
    settings.py show HOST NAME...                       those settings' values alone, one a line
    settings.py compare CONFIG CONFIG...                what clusters of one code set differently

A role's defaults own a setting's default (ours, a Galaxy role's or Kubespray's), and a
config directory (config/ or config.example/) states only what differs. A host resolves
a setting the way Ansible does for inventory variables: the owning default, then the
inventory file's vars of all and of each group, group_vars/all, group_vars of each
group (by depth, priority and name), the inventory file's host vars, host_vars. Play
vars, role vars and set_fact are not settings and are not modelled.

`diff` resolves every host twice, once with the role defaults and config it was last
deployed from and once with the working trees, and prints each value that changes; a
setting that only gained a default (it was unset) is listed apart, and each config file
a value names (the roster, the accounting file) whose content changed, with the
settings that read it. Each host's start is
its own record (roles/deploy_record writes ansible_local.deepops_deploy at the end of a
deploy), read from the controller's fact cache; --from and --config-from set one start
for every host instead. `compare` resolves every
host of each config directory with these role defaults, and prints each setting whose
values are not the same in all of them, with the hosts that hold each: hardware and
addresses, which have to differ, and policy, which differs only for a stated reason.
Nothing is decrypted (a vaulted value is compared as its
ciphertext) and nothing connects to a host.
"""

import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import jinja2
import jinja2.meta
import jinja2.nodes
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[2] / "roles" / "cluster_tools_lib" / "files"))
import cli  # noqa: E402
import yaml_load  # noqa: E402
from cluster_tools.site import order_key  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
KUBESPRAY = "submodules/kubespray"
# What `git` in a commit hook inherits points at this repository's index; a child
# repository (config/, the Kubespray submodule) must not see it. The configuration a
# caller gives every git it starts (git-config(1) GIT_CONFIG_COUNT, GIT_CONFIG_KEY_<n>,
# GIT_CONFIG_VALUE_<n>) names no repository and stays: without it a run as root over a
# checkout another user owns lost its safe.directory, and git refused the checkout.
CALLER_CONFIG = re.compile(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)")
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or CALLER_CONFIG.fullmatch(k)}


def _under(path, prefix):
    """Whether PATH is PREFIX or below it ("" and ".": everything is)."""
    prefix = prefix.rstrip("/")
    return prefix in ("", ".") or path == prefix or path.startswith(prefix + "/")


class Tree:
    """A directory's files, from the working tree or from a git revision.

    rev=None reads the working tree: tracked files when `tracked_only` (a commit holds
    nothing else), otherwise the files git would commit, tracked or not, but never the
    ignored ones or another repository's below it (a worktree or clone inside the
    config); every file but .git's where no repository answers for the directory
    (unversioned). A revision reads that commit's blobs.
    """

    def __init__(self, root, rev=None, tracked_only=True):
        self.root, self.rev, self.tracked_only = Path(root), rev, tracked_only
        self._listed = self._texts = None

    def _git(self, *args, check=True):
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            env=CLEAN_ENV,
            check=check,
        )

    def _listing(self):
        """{path: (kind, id)} of every entry of the revision, asked of git once: a commit
        does not change, and a state of the fleet asks for thousands of its files."""
        if self._listed is None:
            self._listed = {}
            for record in filter(None, self._git("ls-tree", "-r", "-z", self.rev).stdout.split("\0")):
                meta, path = record.split("\t", 1)
                self._listed[path] = tuple(meta.split()[1:3])
        return self._listed

    def _blob(self, rel):
        """The text of the revision's file REL, or None: every blob read in one git
        process at the first call (a process a file took most of sync.py's report)."""
        if self._texts is None:
            blobs = sorted({ident for kind, ident in self._listing().values() if kind == "blob"})
            out = subprocess.run(
                ["git", "cat-file", "--batch"], cwd=self.root, env=CLEAN_ENV, check=True, capture_output=True,
                input="".join(f"{b}\n" for b in blobs).encode(),
            ).stdout  # fmt: skip
            self._texts, at = {}, 0
            for blob in blobs:  # "<id> blob <size>\n<content>\n" each, in the order asked
                end = out.index(b"\n", at)
                size = int(out[at:end].rsplit(b" ", 1)[1])
                self._texts[blob] = out[end + 1 : end + 1 + size]
                at = end + 1 + size + 1
        kind, ident = self._listing().get(rel, (None, None))
        if kind != "blob":
            return None
        # Line ends as a file opened as text reads them.
        text = self._texts[ident].decode("utf-8", "surrogateescape")
        return text.replace("\r\n", "\n").replace("\r", "\n")

    @functools.cached_property
    def unversioned(self):
        """Whether git keeps nothing of this directory: it is in no repository, or in one
        that ignores it, as deepops' does config/ until the site makes that a repository
        of its own. git lists no file there and calls that success, so every setting of
        such a config was read as unset (2026-12-26)."""
        return (
            not self.rev
            and not self.tracked_only
            and self._git("check-ignore", "--no-index", "-q", ".", check=False).returncode != 1
        )

    def files(self, prefix=""):
        """Relative paths of the files under PREFIX."""
        if self.rev:
            return sorted(p for p in self._listing() if _under(p, prefix))
        if not self.root.is_dir():
            return []
        if self.unversioned:
            return self._walked(prefix)
        listed = ["--cached"] if self.tracked_only else ["--cached", "--others", "--exclude-standard"]
        done = self._git("ls-files", "-z", *listed, "--", prefix or ".")
        return sorted(p for p in filter(None, done.stdout.split("\0")) if (self.root / p).is_file())

    def _walked(self, prefix):
        base = self.root / prefix
        if base.is_file():
            return [prefix]
        if not base.is_dir():
            return []
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in base.rglob("*")
            if p.is_file() and ".git" not in p.parts
        )

    def ignored(self, prefix=""):
        """Relative paths of the files under PREFIX the working tree's git ignores (a
        licensed package kept beside the config); none at a revision or unversioned."""
        if self.rev or not (self.root / prefix).exists() or self.unversioned:
            return []
        done = self._git("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", prefix or ".")
        return sorted(p for p in filter(None, done.stdout.split("\0")) if (self.root / p).is_file())

    def blob_ids(self, prefix=""):
        """{path: git blob id} of the files under PREFIX: the commit's at a revision, the
        content on disk otherwise (the id git would give it), so the two agree whenever
        the content does."""
        return {p: self.blob_id(p) for p in self.blobs(prefix)}

    def blobs(self, prefix=""):
        """files(), without the submodules a revision lists."""
        if not self.rev:
            return self.files(prefix)
        return sorted(p for p, (kind, _) in self._listing().items() if kind == "blob" and _under(p, prefix))

    def blob_id(self, rel):
        """The git blob id of the file REL."""
        if self.rev:
            return self._listing()[rel][1]
        path = self.root / rel
        data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

    def text(self, rel):
        """REL's text, or None when it does not exist."""
        if self.rev:
            return self._blob(rel)
        path = self.root / rel
        return path.read_text(errors="ignore") if path.is_file() else None

    def entries(self, sub):
        """{name: is a directory} directly under SUB (an empty directory included, on disk)."""
        if self.rev:
            out = self._git("ls-tree", "-z", self.rev, f"{sub}/", check=False).stdout
            found = {}
            for record in filter(None, out.split("\0")):
                meta, path = record.split("\t", 1)
                found[path.split("/", 1)[1]] = meta.split()[1] == "tree"
            return found
        base = self.root / sub
        return {p.name: p.is_dir() for p in base.iterdir()} if base.is_dir() else {}

    def submodule(self, path):
        """The tree of the submodule at PATH, at the commit this tree records for it."""
        if not self.rev:
            return Tree(self.root / path, tracked_only=self.tracked_only)
        out = self._git("ls-tree", self.rev, "--", path).stdout.split()
        return Tree(self.root / path, rev=out[2] if len(out) > 2 else None)


# Values ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Vault:
    """A vaulted value: equal only to the same ciphertext, never decrypted."""

    ciphertext: str

    def __repr__(self):
        return "<vault>"


class _Loader(yaml_load.Loader):
    pass


_Loader.add_constructor("!vault", lambda loader, node: Vault(loader.construct_scalar(node)))
_Loader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))


def load(text):
    """YAML as Ansible stores variables: a vaulted value stays opaque. None on an error
    or a vault-encrypted file."""
    if text is None or text.lstrip().startswith("$ANSIBLE_VAULT"):
        return None
    try:
        return yaml.load(text, Loader=_Loader)
    except yaml.YAMLError:
        return None


def nodes(text):
    """TEXT's YAML documents as nodes, each with its line; [] for a vault-encrypted file or
    text that is not YAML."""
    if text is None or text.lstrip().startswith("$ANSIBLE_VAULT"):
        return []
    try:
        return [n for n in yaml.compose_all(text, Loader=_Loader) if n is not None]
    except yaml.YAMLError:
        return []


def duplicate_keys(text):
    """(line, key) for each key that appears twice in one mapping of TEXT, its later
    occurrences: Ansible keeps the last and only warns, so the first is silently lost.
    Nothing for a vault-encrypted file or text that is not YAML."""
    found, stack = [], nodes(text)
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode) and key.value != "<<":
                    if key.value in seen:
                        found.append((key.start_mark.line + 1, key.value))
                    seen.add(key.value)
                stack.append(value)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
    return sorted(found)


def plain(value):
    """VALUE with Ansible's tagged str/int/... subclasses turned back into Python's own."""
    if isinstance(value, dict):
        return {plain(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    for kind in (bool, int, float, str):
        if isinstance(value, kind):
            return kind(value)
    return value


def dump(value, block=False):
    """VALUE as YAML: collections inline (for a message), or in block style (for a file)."""
    text = yaml.safe_dump(value, default_flow_style=not block, width=float("inf"), sort_keys=False)
    return text.removesuffix("...\n").strip()


class _Missing:
    def __repr__(self):
        return "<unset>"


MISSING = _Missing()  # no default and no config value
AMBIGUOUS = type("Ambiguous", (), {"__repr__": lambda self: "<roles disagree>"})()
OVERRIDDEN = type("Overridden", (), {"__repr__": lambda self: "<overridden>"})()


# Templates ---------------------------------------------------------------------------

# What a template evaluates: its {{ }} and {% %}, and whole the values of the keys
# Ansible reads as bare expressions; never the prose of a task's name or a message, nor
# a plain string (a list of role names reads no setting). An expression ends at the }} that
# closes it, not at one of a mapping in it or in a string: read to the first, whatever
# followed {'a': {'b': c}} was read by nobody, and a change of it put no component behind
# (podman's ID ranges, 2026-12-26).
_STRING = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
_BRACES = rf"\{{(?:[^{{}}'\"]|{_STRING})*+\}}"
for _ in range(4):  # a mapping in a mapping, to a depth no expression here has
    _BRACES = rf"\{{(?:[^{{}}'\"]|{_STRING}|{_BRACES})*+\}}"
JINJA = re.compile(rf"\{{\{{(?:[^{{}}'\"]|{_STRING}|{_BRACES})*+\}}\}}|\{{\{{.*?\}}\}}|\{{%.*?%\}}", re.S)
BARE = ("when", "that", "failed_when", "changed_when", "until")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class _Known(dict):
    """Every name a known filter or test: a template is only parsed here, never rendered,
    and Jinja refuses to parse one naming a filter it lacks (every Ansible filter)."""

    def __contains__(self, name):
        return True

    def get(self, name, default=None):
        return super().get(name) or _unknown


def _unknown(*args, **kwargs):
    """A filter or test only named, never run."""


# Only parsed, never rendered: Ansible's filters and tests need not be known.
JINJA_ENV = jinja2.Environment()
JINJA_ENV.filters, JINJA_ENV.tests = _Known(JINJA_ENV.filters), _Known(JINJA_ENV.tests)


def evaluated(node, bare=False):
    """The expressions NODE (parsed YAML) evaluates, as text: each string's templates,
    and whole the values of the keys Ansible reads bare (BARE)."""
    if isinstance(node, str):
        return [node] if bare else JINJA.findall(node)
    if isinstance(node, dict):
        return [e for k, v in node.items() for e in evaluated(v, bare or k in BARE)]
    if isinstance(node, list):
        return [e for v in node for e in evaluated(v, bare)]
    return []


# A quoted string of an expression.
LITERAL = re.compile(r"'[^']*'|\"[^\"]*\"")


def evaluated_words(node, bare=False):
    """The identifiers NODE (parsed YAML) evaluates. A quoted word may be a setting read by
    name, the parts of a quoted path never are: 'playbooks/generic/people.yml' in a table
    every component reads made each of them a reader of the site's people (2026-12-17)."""
    return words_of(" ".join(evaluated(node, bare)))


def words_of(expression):
    """The identifiers of EXPRESSION, the parts of a quoted path left out."""
    return set(IDENTIFIER.findall(LITERAL.sub(lambda m: "''" if "/" in m[0] else m[0], expression)))


def templates(value):
    """The strings of VALUE (a mapping's and a list's values too) that are templates."""
    if isinstance(value, str):
        return [value] if JINJA.search(value) else []
    if isinstance(value, dict):
        return [s for v in value.values() for s in templates(v)]
    if isinstance(value, list):
        return [s for v in value for s in templates(v)]
    return []


# A config file named through inventory_dir, in a default or a config value.
CONFIG_PATH = re.compile(r"inventory_dir\s*\}\}\s*/([\w./-]+)|inventory_dir\s*~\s*['\"]/([\w./-]+)['\"]")


def config_files(texts):
    """The config paths (relative to the config directory) TEXTS name via inventory_dir."""
    out = set()
    for text in texts:
        for a, b in CONFIG_PATH.findall(text):
            out.add((a or b).strip("/"))
    return out


def names_read(value):
    """The variables VALUE's templates read (a mapping's and a list's values too): those
    Jinja finds undeclared, and a quoted word that is a name (hostvars[h]['x'],
    lookup('vars', 'x')), never a filter or an attribute; every identifier of the
    expressions where Jinja cannot parse one."""
    return set().union(*(_template_names(text) for text in templates(value)))


@functools.lru_cache(maxsize=None)
def _template_names(text):
    """names_read() of the one template TEXT, parsed once: every host's values and every
    component's defaults hold the same templates many times."""
    try:
        # A regex's backslash in a string literal ("\\S") is Jinja's deprecation to warn
        # of, not ours: every component digest of a play's end printed it.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            tree = JINJA_ENV.parse(text)
        found = jinja2.meta.find_undeclared_variables(tree)
        # A dict literal's key and a word compared against name no variable
        # ({'nameservers': ...}, x == 'people'); every other quoted word might.
        values = {id(p.key) for p in tree.find_all(jinja2.nodes.Pair)}
        for compare in tree.find_all(jinja2.nodes.Compare):
            values |= {id(compare.expr)} | {id(o.expr) for o in compare.ops}
        found |= {c.value for c in tree.find_all(jinja2.nodes.Const)
                  if isinstance(c.value, str) and IDENTIFIER.fullmatch(c.value) and id(c) not in values}  # fmt: skip
    except jinja2.TemplateSyntaxError:
        found = set(IDENTIFIER.findall(" ".join(JINJA.findall(text))))
    return frozenset(found)


# Owners ------------------------------------------------------------------------------


@dataclass
class Owner:
    """The role defaults that define a setting; value is AMBIGUOUS when they disagree."""

    paths: list
    value: object

    @property
    def roles(self):
        """The owning roles by the name a play lists them under (kubernetes/client)."""
        out = set()
        for path in self.paths:
            parts = PurePosixPath(path).parts
            start = 2 if path.startswith(("roles/galaxy/", f"{KUBESPRAY}/")) else 1
            start += 1 if path.startswith(f"{KUBESPRAY}/") else 0
            out.add("/".join(parts[start : parts.index("defaults")]))
        return out


# Settings our plays read although the upstream role whose defaults define them is never
# loaded there: for our code they have no default, so config sets them.
NOT_OURS = {
    # Kubespray's kubernetes/client role; playbooks/k8s-cluster.yml fetches kubectl and
    # admin.conf from where that role puts them.
    "artifacts_dir",
}


def _defaults_files(tree, under):
    """The role defaults files under UNDER: defaults/main.y*ml and defaults/main/*.y*ml."""
    for rel in tree.files(under):
        parts = PurePosixPath(rel).parts
        if "defaults" not in parts or "molecule" in parts or not rel.endswith((".yml", ".yaml")):
            continue
        tail = parts[parts.index("defaults") + 1 :]
        if (len(tail) == 1 and tail[0] in ("main.yml", "main.yaml")) or (
            len(tail) == 2 and tail[0] == "main"
        ):
            yield rel


def owners(tree=None, private=False):
    """{name: Owner} from every role's defaults: ours and Galaxy's under roles/, and
    Kubespray's (at the commit TREE records for the submodule). A name starting with
    an underscore is a role's private helper, never a setting: PRIVATE keeps them too,
    for rendering a role's own expressions (component_pins.py)."""
    tree = tree or Tree(ROOT)
    found = {}
    # Galaxy roles are installed, never committed: read from disk at any revision.
    galaxy = Tree(ROOT / "roles" / "galaxy", tracked_only=False)
    sources = [(tree, "roles", ""), (galaxy, "", "roles/galaxy/")]
    kubespray = tree.submodule(KUBESPRAY)
    if (kubespray.root / ".git").exists():
        sources.append((kubespray, "roles", f"{KUBESPRAY}/"))
    for src, under, prefix in sources:
        for rel in _defaults_files(src, under):
            if src is tree and rel.startswith("roles/galaxy/"):
                continue
            data = load(src.text(rel))
            if not isinstance(data, dict):
                continue
            where = prefix + rel
            for name, value in data.items():
                if isinstance(name, str) and (private or not name.startswith("_")) and name not in NOT_OURS:
                    found.setdefault(name, []).append((where, value))
    result = {}
    for name, defs in found.items():
        values = [v for _, v in defs]
        same = all(v == values[0] for v in values)
        result[name] = Owner([p for p, _ in defs], values[0] if same else AMBIGUOUS)
    return result


# Variable files ----------------------------------------------------------------------


@dataclass
class Entry:
    """One setting a variable file sets (active) or shows commented ("#name: value")."""

    name: str
    line: int  # 1-based line of "name:"
    end: int  # last line of its value
    active: bool
    value: object
    pinned: bool  # the comment line right above starts with "# site:"
    example: bool  # commented, and its first line ends in "# example"


EXAMPLE_MARK = re.compile(r"\s#\s*example\s*$")


def _is_continuation(line, active):
    """Whether LINE continues the value of the setting above it."""
    if active:
        return line.startswith((" ", "\t", "-")) or line == ""
    if not line.startswith("#"):
        return False
    return line[1:].startswith(("  ", "\t", "- "))


def entries(text):
    """The settings in a group_vars or host_vars file, in order.

    An active setting is a top-level key; a commented one is "#name:" (no space after
    the #) and the "#  ..." lines below it. "# text", with one space, is prose. A
    commented setting shows its owner's default unless its first line ends in
    "# example": then it shows a value a site might set.
    """
    lines = text.splitlines()
    out, i = [], 0
    data = load(text)
    data = data if isinstance(data, dict) else {}
    while i < len(lines):
        line = lines[i]
        active = not line.startswith(("#", " ", "\t", "-")) and ":" in line
        commented = line.startswith("#") and not line.startswith(("# ", "##")) and ":" in line
        head = line if active else line[1:]
        name = head.split(":", 1)[0]
        if not (active or commented) or not name.isidentifier() or name != name.strip():
            i += 1
            continue
        end = i
        while end + 1 < len(lines) and _is_continuation(lines[end + 1], active):
            end += 1
        while end > i and lines[end].strip() in ("", "#"):
            end -= 1
        if active:
            value = data.get(name, MISSING)
        else:
            block = load("".join(raw[1:] + "\n" for raw in lines[i : end + 1]))
            value = block.get(name, MISSING) if isinstance(block, dict) else MISSING
        pinned = i > 0 and lines[i - 1].startswith("# site:")
        example = not active and EXAMPLE_MARK.search(line) is not None
        out.append(Entry(name, i + 1, end + 1, active, value, pinned, example))
        i = end + 1
    return out


# Config directories ------------------------------------------------------------------


@dataclass
class Source:
    """A variable file of a config directory and the hosts it applies to."""

    rel: str  # e.g. group_vars/all.yml, host_vars/gpu01
    kind: str  # "group" or "host"
    entity: str  # the group or host name
    entries: list


# ansible-core's YAML_FILENAME_EXTENSIONS: the extensions a vars file may have.
VAR_EXTENSIONS = (".yml", ".yaml", ".json")
VAR_DIRS = {"group_vars": "group", "host_vars": "host"}


def var_entity(name):
    """The host or group a name directly under group_vars or host_vars is for: the name
    without one of VAR_EXTENSIONS, else the whole name (a host gpu1.example.org)."""
    return next((name[: -len(e)] for e in VAR_EXTENSIONS if name.endswith(e)), name)


def var_files(rels):
    """{rel: (kind, entity)} of RELS (paths in a config directory) that Ansible's
    host_group_vars reads, kind "group" or "host", in RELS' order: the one rule every
    reader of group_vars and host_vars here applies.

    ansible-core's DataLoader: under group_vars/ or host_vars/, an entity's vars are the
    first of NAME, NAME.yml, NAME.yaml, NAME.json that exists (find_vars_files: the
    others are never read); of a directory, every file below it whose name is not hidden
    (.name) or a backup (name~) and has no extension or one of VAR_EXTENSIONS, in
    subdirectories that have no extension (_get_dir_vars_files). A README.md or a
    people.yml~ there is no one's vars."""
    tops = {}  # (sub, entity) -> the names directly under SUB that are its candidates
    picked = []
    for rel in rels:
        parts = PurePosixPath(rel).parts
        if len(parts) < 2 or parts[0] not in VAR_DIRS:
            continue
        top, below = parts[1], parts[2:]
        entity = var_entity(top)
        tops.setdefault((parts[0], entity), set()).add(top)  # it exists, read or not
        if any(p.startswith(".") or p.endswith("~") for p in parts[1:]):
            continue
        if below and (
            any(os.path.splitext(p)[1] for p in below[:-1])
            or os.path.splitext(below[-1])[1] not in ("", *VAR_EXTENSIONS)
        ):
            continue
        picked.append((rel, parts[0], top, entity))
    first = {
        key: next(entity + e for e in ("", *VAR_EXTENSIONS) if entity + e in names)
        for key, names in tops.items()
        for entity in [key[1]]
    }
    return {rel: (VAR_DIRS[sub], entity) for rel, sub, top, entity in picked if first[(sub, entity)] == top}


def entity_files(config, sub, name=None):
    """The files of CONFIG that Ansible reads for NAME, a group (SUB "group_vars") or a
    host ("host_vars"); of every one when NAME is None. {path: entity}, in order."""
    config = Path(config)
    rels = sorted(p.relative_to(config).as_posix() for p in (config / sub).rglob("*") if p.is_file())
    return {config / rel: entity for rel, (_, entity) in var_files(rels).items() if name in (None, entity)}


class Config:
    """A config directory (config/ or config.example/): its inventory, and the
    group_vars and host_vars files Ansible reads (var_files), from TREE (a working tree
    or a revision)."""

    def __init__(self, tree, inventory="inventory"):
        self.tree = tree
        self.sources = []
        for rel, (kind, entity) in var_files(tree.files("group_vars") + tree.files("host_vars")).items():
            text = tree.text(rel) or ""
            self.sources.append(Source(rel, kind, entity, entries(text)))
        self._load_inventory(tree.text(inventory))

    def _load_inventory(self, text):
        """Hosts, each host's groups in Ansible's order, each group's hosts (group_hosts:
        Ansible's groups), and the inventory file's own vars."""
        self.hosts, self.group_hosts, self.inv_group_vars, self.inv_host_vars = {}, {}, {}, {}
        if text is None:
            return
        # The repository's ansible.cfg, wherever this runs from: it keeps group names such
        # as slurm-node as written (force_valid_group_names). An inventory that does not
        # parse is an error here, never an empty one.
        os.environ.setdefault("ANSIBLE_CONFIG", str(ROOT / "ansible.cfg"))
        os.environ["ANSIBLE_INVENTORY_UNPARSED_FAILED"] = "true"
        from ansible.inventory.helpers import sort_groups
        from ansible.inventory.manager import InventoryManager
        from ansible.parsing.dataloader import DataLoader
        from ansible.utils.display import Display

        Display().verbosity = -1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inventory"
            path.write_text(text)
            inv = InventoryManager(loader=DataLoader(), sources=[str(path)])
            for host in inv.get_hosts():
                groups = sort_groups(host.get_groups())
                self.hosts[host.name] = [g.name for g in groups]
                # The parser's own inventory_file/inventory_dir name the temporary copy.
                self.inv_host_vars[host.name] = {
                    k: plain(v) for k, v in host.vars.items() if k not in ("inventory_file", "inventory_dir")
                }
                for g in groups:
                    self.inv_group_vars[g.name] = {k: plain(v) for k, v in g.vars.items()}
            # Each group's hosts in the group's own order, all included: Ansible's groups.
            # Not in the inventory's host order: the failover group's order is the order
            # its hosts take over, and the expected state read the first one wrong.
            self.group_hosts = {name: hosts for name, hosts in inv.get_groups_dict().items() if hosts}

    @functools.cached_property
    def in_order(self):
        """The hosts as every list has them: what roles/slurm_paths publishes to the commands
        (slurm_hosts_shown), from the same filters."""
        import plugin_modules

        machines, slurm = (plugin_modules.load(f"plugins/filter/{f}.py") for f in ("machines", "slurm_conf"))
        groups = {**self.group_hosts, "all": list(self.hosts)}
        hosts = machines.failover_order(machines.machines(groups), groups)
        said = {h: {} for h in hosts}
        for h in hosts:
            for _, given in self.chain(h):
                said[h].update({n: i.value if isinstance(i, Entry) else i for n, i in given.items()})
        clusters = slurm.slurm_clusters(
            machines.machines(groups, "slurm-cluster", "slurm-master", "slurm-node"), said
        )
        by = next(
            (v["slurm_pool_order"] for v in said.values() if v.get("slurm_pool_order")), slurm.pools.ORDERS[0]
        )
        return slurm.slurm_hosts_shown(hosts, said, clusters, by)

    def host_key(self, host):
        """The sort key of HOST in every list of this config's hosts."""
        return order_key(host, self.in_order)

    def chain(self, host):
        """HOST's variable sources, lowest precedence first: (label, {name: Entry or value})."""
        # A group no inventory host is in is resolved for a host of only that group.
        groups = self.hosts.get(host) or (["all", host[1:]] if host.startswith("@") else ["all"])
        by_entity = {}
        for src in self.sources:
            by_entity.setdefault((src.kind, src.entity), []).append(src)
        out = []
        for g in ["all"] + [g for g in groups if g != "all"]:
            if self.inv_group_vars.get(g):
                out.append((f"inventory [{g}:vars]", self.inv_group_vars[g]))
        for g in ["all"] + [g for g in groups if g != "all"]:
            for src in by_entity.get(("group", g), []):
                out.append((src.rel, {e.name: e for e in src.entries if e.active}))
        if self.inv_host_vars.get(host):
            out.append((f"inventory {host}", self.inv_host_vars[host]))
        for src in by_entity.get(("host", host), []):
            out.append((src.rel, {e.name: e for e in src.entries if e.active}))
        return out

    def hosts_of(self, src):
        """The hosts SRC applies to; a group without inventory hosts stands for one
        host of its own, "@group", so its lines are still judged."""
        if src.kind == "host":
            return [src.entity]
        found = (
            sorted(self.hosts, key=self.host_key)
            if src.entity == "all"
            else self.group_hosts.get(src.entity, [])
        )
        return found or [f"@{src.entity}"]

    def resolve(self, host, owner_map):
        """{name: (value, where)} for every setting HOST resolves."""
        values = {n: (o.value, o.paths[0]) for n, o in owner_map.items()}
        for label, settings in self.chain(host):
            for name, item in settings.items():
                values[name] = (item.value if isinstance(item, Entry) else item, label)
        return values

    def below(self, host, src, name, owner_map):
        """What HOST would get for NAME without SRC's line, or OVERRIDDEN when SRC does
        not decide it there (a more specific source sets it too)."""
        chain = self.chain(host)
        labels = [label for label, settings in chain if name in settings]
        if not labels or labels[-1] != src.rel:
            return OVERRIDDEN
        lower = MISSING
        owner = owner_map.get(name)
        if owner is not None:
            lower = owner.value
        for label, settings in chain:
            if label == src.rel:
                break
            if name in settings:
                item = settings[name]
                lower = item.value if isinstance(item, Entry) else item
        return lower


def redundant(config, owner_map):
    """(Source, Entry) for each active setting equal to what every host it decides would
    get without it, and (Source, Entry) for one no host takes (always overridden)."""
    same, unused = [], []
    for src in config.sources:
        hosts = config.hosts_of(src)
        for e in (e for e in src.entries if e.active):
            if isinstance(e.value, Vault) or e.value is MISSING:
                continue
            lows = [config.below(h, src, e.name, owner_map) for h in hosts]
            deciding = [low for low in lows if low is not OVERRIDDEN]
            if not deciding:
                unused.append((src, e))
            elif all(low is not AMBIGUOUS and low is not MISSING and low == e.value for low in deciding):
                same.append((src, e))
    return same, unused


# Command line ------------------------------------------------------------------------


def site_tree(config_dir, rev=None):
    return Tree(config_dir, rev=rev, tracked_only=False)


def site_rev(config_dir):
    """The revision of the site config CONFIG_DIR a check reads, or None for its working
    tree. The site's own commit hook (scripts/deepops/config-pre-commit.sh) passes what is
    being committed (DEEPOPS_SITE_REV, a tree); deepops' commit hook (pre-commit sets
    PRE_COMMIT) reads the site as committed (HEAD), when it has a commit: one session's
    half-done edit there must not block every other's commit."""
    # The tree names a revision of the config DEEPOPS_CONFIG_DIR names, no other: a test's
    # own config read meanwhile is read as it is.
    named = os.environ.get("DEEPOPS_CONFIG_DIR")
    if os.environ.get("DEEPOPS_SITE_REV") and (
        not named or Path(named).resolve() == Path(config_dir).resolve()
    ):
        return os.environ["DEEPOPS_SITE_REV"]
    if not (os.environ.get("PRE_COMMIT") and (Path(config_dir) / ".git").exists()):
        return None
    head = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=config_dir, capture_output=True, env=CLEAN_ENV
    )
    return "HEAD" if head.returncode == 0 else None


def changes(old, old_owners, new, new_owners, hosts=None):
    """{host: [(name, before, after, where)]} for every value that differs between two
    (Config, owners) states, for HOSTS (default: every host either state has)."""
    out = {}
    for host in sorted(hosts if hosts is not None else set(old.hosts) | set(new.hosts), key=new.host_key):
        before, after = old.resolve(host, old_owners), new.resolve(host, new_owners)
        rows = []
        for name in sorted(set(before) | set(after)):
            (b, bw), (a, aw) = before.get(name, (MISSING, "")), after.get(name, (MISSING, ""))
            if b != a:
                rows.append((name, b, a, aw or bw))
        if rows:
            out[host] = rows
    return out


def _file_state(tree, rel):
    """{path: content id} of the config files under REL in TREE: a YAML file by what it
    says (a comment changes nothing), any other by its bytes."""
    out = {}
    for path, blob in tree.blob_ids(rel).items():
        data = load(tree.text(path)) if path.endswith((".yml", ".yaml")) else None
        out[path] = blob if data is None else json.dumps(data, sort_keys=True, default=repr)
    return out


def file_changes(old, new, new_owners, hosts=None):
    """{host: [(config file, the settings that read it)]} for each config file a
    setting's value names (through inventory_dir, in a mapping or a list too) whose
    content differs between OLD and NEW (two Config): a value that reads a file (the
    roster through people_roster, the accounting file) stays the same text when the file
    changes, so changes() never says it."""
    out, states = {}, {}
    for host in sorted(hosts if hosts is not None else new.hosts, key=new.host_key):
        reads = {}
        for name, (value, _) in new.resolve(host, new_owners).items():
            for rel in config_files(templates(value)):
                reads.setdefault(rel, set()).add(name)
        rows = []
        for rel, names in sorted(reads.items()):
            if rel not in states:
                states[rel] = _file_state(old.tree, rel) != _file_state(new.tree, rel)
            if states[rel]:
                rows.append((rel, sorted(names)))
        if rows:
            out[host] = rows
    return out


def deployed(config_dir, hosts):
    """{host: record}: each host's latest deploy record (ansible_local.deepops_deploy),
    read through Ansible from the controller's fact cache. An ad-hoc debug task runs on
    the controller, so nothing connects to a host; a host without a fresh cached record
    is left out."""
    ansible = Path(sys.executable).with_name("ansible")
    # The configured inventory, not one given with -i: only its facts are kept
    # (plugins/cache/inventory_facts.py).
    env = dict(CLEAN_ENV, ANSIBLE_LOAD_CALLBACK_PLUGINS="1", ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
               ANSIBLE_INVENTORY=str(Path(config_dir).resolve() / "inventory"))  # fmt: skip
    out = subprocess.run(
        [str(ansible) if ansible.exists() else "ansible", ":".join(hosts), "-m", "ansible.builtin.debug", "-a", "var=ansible_local.deepops_deploy"],
        cwd=ROOT, capture_output=True, text=True, errors="replace", env=env,
    )  # fmt: skip
    try:
        results = json.loads(out.stdout)["plays"][0]["tasks"][0]["hosts"]
    except (ValueError, KeyError, IndexError):
        # Read as "no host has a record", every host was reported never deployed.
        said = (out.stderr.strip().splitlines() or ["no output"])[-1]
        raise SystemExit(
            f"settings: could not read the deploy records through ansible (exit {out.returncode}): {said}"
        )
    found = {}
    for host, result in results.items():
        records = result.get("ansible_local.deepops_deploy")
        if isinstance(records, dict) and records:
            starts = [start(r) for r in records.values() if isinstance(r, dict)]
            starts = [r for r in starts if r]
            if starts:
                found[host] = max(starts, key=lambda r: r.get("time", ""))
    return found


def held(root, rev):
    """Whether the repository of ROOT has the commit REV; none in a config no repository
    of its own keeps (Tree.unversioned: git would answer for deepops')."""
    done = subprocess.run(
        ["git", "cat-file", "-e", f"{rev}^{{commit}}"], cwd=root, capture_output=True, env=CLEAN_ENV
    )
    return done.returncode == 0 and not site_tree(root).unversioned


def start(deploy):
    """Where a deploy's diff starts: its last full run (every tag), else its last partial
    one (roles/deploy_record keeps both; a flat record is the earlier layout's full run)."""
    if "deepops" in deploy:
        return deploy
    return deploy.get("full") or deploy.get("partial")


def cmd_diff(args):
    config_dir = Path(args.config)
    new = Config(site_tree(config_dir))
    new_owners = owners(Tree(ROOT))
    starts = {}  # (deepops rev, config rev) -> hosts
    if args.from_rev:
        starts[(args.from_rev, args.config_from)] = sorted(new.hosts, key=new.host_key)
    else:
        records = deployed(config_dir, sorted(new.hosts, key=new.host_key))
        known = {}
        for host in sorted(new.hosts, key=new.host_key):
            if host in records:
                r = records[host]
                if not known.setdefault(r["deepops"], held(ROOT, r["deepops"])):
                    print(
                        f"{host}: last deployed {r['time']} from deepops {r['deepops'][:8] or '(none)'}, a commit "
                        "this clone does not have: fetch it, or pass --from REV"
                    )
                    continue
                config_rev = r["config"]
                if not known.setdefault(config_rev, held(config_dir, config_rev)):
                    config_rev = ""
                starts.setdefault((r["deepops"], config_rev), []).append(host)
                notes = [
                    f"{tree} had uncommitted changes"
                    for tree in ("deepops", "config")
                    if r.get(f"{tree}_dirty")
                ]
                if not config_rev:
                    notes.append(
                        "the config it was deployed from is no commit of this config's repository, so a "
                        "change of the config since is not shown"
                    )
                if r.get("tags") not in (["all"], None):
                    notes.append(f"no full run recorded, only one of tags {', '.join(r.get('tags') or [])}")
                if notes:
                    print(
                        f"{host}: last deployed {r['time']}: "
                        + "; ".join(notes)
                        + ", so the start is approximate"
                    )
        missing = sorted(set(new.hosts) - set(records), key=new.host_key)
        if missing:
            print(
                f"no deploy record cached for {', '.join(missing)}: they were never deployed with one, or the "
                "cache expired. Refresh it (this connects): uv run ansible "
                f"{':'.join(missing)} -m ansible.builtin.setup -a filter=ansible_local; or pass --from REV."
            )
    found, files = {}, {}
    for (rev, config_rev), hosts in starts.items():
        old = Config(site_tree(config_dir, config_rev or None))
        found.update(changes(old, owners(Tree(ROOT, rev=rev)), new, new_owners, hosts))
        files.update(file_changes(old, new, new_owners, hosts))
    # Hosts that change alike print once, together.
    groups = {}
    for host in sorted(set(found) | set(files), key=new.host_key):
        rows, read = found.get(host, []), files.get(host, [])
        groups.setdefault(repr((rows, read)), (rows, read, []))[2].append(host)
    for rows, read, hosts in groups.values():
        print(f"{', '.join(hosts)}:")
        for name, before, after, where in (row for row in rows if row[1] is not MISSING):
            print(f"  {name}: {show(before)} -> {show(after)}  ({where})")
        added = [name for name, before, *_ in rows if before is MISSING]
        if added:
            print(f"  newly defined (they were unset): {', '.join(added)}")
        for rel, names in read:
            print(f"  {rel} changed, which {', '.join(names)} read{'s' if len(names) == 1 else ''}")
    if starts and not found and not files:
        compared = sum(len(h) for h in starts.values())
        print(f"no setting changes on the {compared} host(s) compared")
    return 0


def show(value):
    return repr(value) if value is MISSING or value is AMBIGUOUS or isinstance(value, Vault) else dump(value)


def cmd_show(args):
    config = Config(site_tree(Path(args.config)))
    if args.host not in config.hosts:
        print(f"{args.host} is not in {args.config}/inventory", file=sys.stderr)
        return 2
    resolved = config.resolve(args.host, owners())
    if args.names:  # for a script: the value alone, and an unset name fails
        unset = [name for name in args.names if name not in resolved or resolved[name][0] is MISSING]
        if unset:
            print(f"not set for {args.host}: {', '.join(unset)}", file=sys.stderr)
            return 1
        for name in args.names:
            print(show(resolved[name][0]))
        return 0
    for name, (value, where) in sorted(resolved.items()):
        print(f"{name}: {show(value)}  ({where})")
    return 0


def values(config, owner_map):
    """{setting: {value as shown: [host]}} of every host of CONFIG."""
    out = {}
    for host in config.hosts:
        for name, (value, _) in config.resolve(host, owner_map).items():
            out.setdefault(name, {}).setdefault(show(value), []).append(host)
    return out


def differing(sites):
    """[(setting, [{value: [host]} of each of SITES])] of the settings whose values are not
    the same in all of SITES (values()); one a site does not resolve is unset there."""
    unset = {repr(MISSING): []}
    rows = [(name, [site.get(name, unset) for site in sites]) for name in sorted(set().union(*sites))]
    return [(name, row) for name, row in rows if len({frozenset(held) for held in row}) > 1]


def cmd_compare(args):
    owner_map = owners()
    sites = [values(Config(site_tree(Path(c))), owner_map) for c in args.configs]
    rows = differing(sites)
    for name, row in rows:
        print(name)
        for config, held in zip(args.configs, row):
            for value, hosts in held.items():
                where = f"  ({', '.join(hosts)})" if len(held) > 1 else ""
                print(f"  {config}: {value}{where}")
    print(f"{len(rows)} of {len(set().union(*sites))} settings differ", file=sys.stderr)
    return 0


def main(argv=None):
    parser = cli.parser(__doc__)
    parser.add_argument("--config", default=os.environ.get("DEEPOPS_CONFIG_DIR", str(ROOT / "config")))
    sub = parser.add_subparsers(dest="command", required=True)
    diff = sub.add_parser("diff", help="per-host setting changes since a revision")
    diff.add_argument("--from", dest="from_rev", help="deepops revision to start every host from")
    diff.add_argument("--config-from", help="with --from: the config revision (default: config as it is)")
    diff.set_defaults(func=cmd_diff)
    show_p = sub.add_parser("show", help="every setting a host resolves")
    show_p.add_argument("host")
    show_p.add_argument("names", nargs="*", metavar="NAME", help="print only these settings' values")
    show_p.set_defaults(func=cmd_show)
    compare = sub.add_parser("compare", help="the settings that differ between clusters' configs")
    compare.add_argument("configs", nargs="+", metavar="CONFIG", help="each cluster's config directory")
    compare.set_defaults(func=cmd_compare)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
