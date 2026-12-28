"""repo_package: install packages with apt or dnf, previewing under --check what comes
from a repository the same run adds.

roles/package_repos adds a repository under --check without writing it or refreshing
the package index, so apt and dnf do not know its packages yet, and the install that
follows failed every preview of a first deploy (Slurm, Docker, the CUDA and NVIDIA
container toolkits, MOFED, a dnf module stream). package_repos notes
each repository a preview adds that way (package_repos_unrefreshed); repo_package runs
the package manager's module with the task's arguments, and when that fails under
--check while such a repository is pending, it reports the install as the change it
will be, the module's message beside it. A real run, or a preview with no repository
pending, is exactly the module's.

A preview removes nothing either: roles/host_baseline (tasks_from absent) notes what
the run would remove (host_baseline_unremoved), and an apt install the removal makes
possible (another driver's leftovers in the way) failed its preview. When an apt install
fails under --check with removals pending, repo_package asks apt about the host as the
run leaves it: apt-get simulates the install against a copy of dpkg's status without
the removed packages (-o Dir::State::status). One transaction that removes and installs
is not the run: apt resolves it as a whole and refused what the run's removal, then its
install, does (an i386 library holding its amd64 twin, 2026-11). apt's answer is the
preview, a change when it would succeed, the failure (with apt's reason) when not.

A preview names what it would install (repo_package_installs: apt's simulation lists
them, the dnf module its transaction's install set), so a task after it can tell what the
install brings (a kernel module, say) rather than only that it changes something.

`refuse` (regular expressions on package names, with `refuse_reason`) keeps an install
from bringing what it must not, as the package manager's module resolves it: a run first
asks the module itself under check mode (its own semantics: a package already present
stays as it is), a preview reads its own answer, and an install that would bring a
refused package fails naming it and the reason. A separate apt-get simulation named every
package, upgrading the ones present, and refused installs the module never makes. A
driver install that pulled a new kernel onto some nodes only (the archive's prebuilt
NVIDIA modules for the newer kernel, 2026-11) is refused that way: kernels change on
every node at once, in a maintenance upgrade.

The packages unattended upgrades hold back (os_updates_held_back: one list, the site's
if it sets one, else roles/os_updates' default) bind an install too: one that would
upgrade or remove a held package (a new mariadb plugin pinned to a newer server, a
library needing a newer libc6) restarts what the hold keeps running, so it is refused,
naming the packages, before anything is installed (a run asks the module under check mode
first, as for `refuse`; a preview reads its own answer). A role owns the held stacks (the
list's globs) of the packages it installs by name: the task's own names, and what the
host's component record (or this run's note) has under the task's role; it upgrades its
own stack (the driver role, libnvidia-* with nvidia-driver-*). A held package installed
new changes nothing that runs and is not refused. `replaces` names the held packages the
install is meant to take out (chrony conflicts with systemd-timesyncd, which apt removes
for it): those alone, not the rest of their stack. apt's answer is its simulation
(module_utils/apt_simulation.py), dnf's the transaction its module lists
(module_utils/dnf_transaction.py: a held package in the remove set is upgraded,
downgraded or removed).

A package a task names is the host's own once installed, as apt-get install makes it
(the apt module marks every named package manual). The dnf module leaves a package that
is present already as it was: installed as another package's dependency, it stays one,
and leaves with that package (dnf's clean_requirements_on_remove, on by default, and
autoremove): Warewulf 3's removal would have taken the hub's MariaDB, the Slurm
accounting database the slurm role installs by name, which Warewulf 3 had pulled in
first (2026-12-12). After a dnf install repo_package marks each named package that is
installed as a dependency as installed by the user (dnf mark install; dnf5 mark user).

An install whose packages are all on the host already changes nothing, and the host's
package database says so at once (present_command: one read, no index, no network). The
module runs only where the read leaves something to do or to judge: a package missing, a
name that is no package's own (a provide, a version, a group, a file), an argument that
asks for more than presence (PRESENT_ARGS). The module asked dnf three times for each such
task, the repositories' metadata with it: ten minutes of a whole deploy to 31 hosts
(2026-12-17).

`automatic: true` (apt) is for packages that come and go with another (a kernel's headers,
roles/host_baseline kernel_packages): one that is there stays as it is marked. Without it
the module marks it manual again in every run, and the mark the caller sets after an install
was a change each time (2026-12-26).

`files` (in place of `name`) is a list of package files on the host installed in one
transaction, as `apt install ./a.deb ./b.deb` and `dnf install ./a.rpm ./b.rpm` do: an
upgrade, a downgrade, or a package that replaces one it conflicts with. The apt module's
`deb` checks each file alone against what is installed, so packages that depend on each
other at one version could be upgraded only by removing them first, the host without
them meanwhile. On apt, apt's simulation decides what there is to do; on dnf, the module
takes the files in one transaction (allow_downgrade: dnf(8) install "will install the
desired version, no matter which version of the package is already installed"), and
removes what they conflict with in it, as apt does (allowerasing: dnf(8) --allowerasing,
"Allow erasing of installed packages to resolve dependencies"; without it dnf refuses the
transaction: enroot-hardened declares Conflicts: enroot). The hold above binds both: a
held package in the remove set refuses the install. A package file's signature is checked
as dnf checks it: only where the host's dnf sets localpkg_gpgcheck (dnf.conf(5): "Whether
to perform a GPG signature check on local packages", default False). The dnf module checks
every package unless told not to (ansible-core's module_utils/_embed/dnf.py sets
localpkg_gpgcheck from disable_gpg_check), and that switch turns the repositories' checks
off as well; so a files install that dnf would not check runs with it, and refuses a
transaction that would also bring a package from a repository, which would go unchecked
(install that one first, by name).

Every install names its packages for the host's record (roles/component_record,
tasks_from sources): what a role installs by name is what the host is meant to have, so
no role restates its packages in a list for the record to read. The names (versions,
architectures and files left off; a package file's own name, read from the file) are kept in a
host fact, deepops_packages_named, under this run (module_utils/deepops_run.py: the fact
cache would hand the last run's to the next) and under the roles that asked: the task's
role and every role that included it or depends on it, of which the ones the play
applies itself and the outermost count (a helper such as python_venv installs for its
caller); a play's own task counts under its file. The play's end writes them to the
record. Under --check the names are noted and nothing is written. A version dnf takes in
the name itself (docker-ce-29.10.2) rpm reads back off the installed package: noted as it
was given, it named a package no host has, and the installed one read as claimed by nobody. A task that removes
(state absent), and names apt and dnf read as more than one package (a glob, a group),
name nothing, and neither does a delegated install (the fact is the play host's). A
package file's own name is read from it (dpkg-deb -f, rpm -qp).

What an install brings is downloaded first, within deepops_package_download_limit
(roles/deepops_paths) however slow or broken the way to the repository is, and installed
from the package manager's cache: plugins/packages/bounded.sh, as every apt-get and dnf
command line of the roles is run. The module has no such limit: apt and dnf both wait for
ever for a server that sends a few bytes a second, and dnf gives up the whole transaction
when one package's transfer broke four times (NVIDIA's, 2026-12-26). What is downloaded is
the transaction the module's preview resolved, each package at its version (fetch_argv);
a download that did not end in time fails with nothing installed, and any other trouble
is left for the module to name.

The index can change before the install: another process renews it, or the next mirror asked
holds another day's (nvidia_dcgm on Rocky 9, 2026-12-27). What the module then resolves is not
what was previewed and downloaded. dnf, held to its cache, refuses it (CACHE_LACKS); apt would
download the other versions itself, unbounded, and no refusal or hold had seen them, so apt is
asked again after the download. Either way the install is previewed and judged anew, downloaded
and installed, once more and no further, and the task's message says so.

The module is `use` (apt or dnf; default: the host's package manager, as
ansible.builtin.package finds it), which takes every other argument as given.
"""

from __future__ import annotations

import re
import shlex
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "module_utils"))
import dnf_transaction  # noqa: E402
from apt_simulation import held_changes  # noqa: E402
from deepops_play import own_roles  # noqa: E402
from deepops_run import run_id  # noqa: E402
from deepops_task_vars import task_var  # noqa: E402

FACT = "deepops_packages_named"
HELD_DEFAULTS = Path(__file__).resolve().parents[2] / "roles" / "os_updates" / "defaults" / "main.yml"
BOUNDED = (Path(__file__).resolve().parents[1] / "packages" / "bounded.sh").read_text()
MODULES = {"apt": "ansible.legacy.apt", "dnf": "ansible.legacy.dnf", "dnf5": "ansible.legacy.dnf5"}


def preview(result, pending, names):
    """The failed preview of an install from a repository not yet indexed, as a change."""
    shown = ", ".join(str(n) for n in names) if isinstance(names, list) else str(names)
    return {
        "changed": True,
        "msg": (
            f"would install {shown} once {', '.join(pending)} is added (the preview cannot "
            f"read its packages yet: {result.get('msg', '').strip()})"
        ),
        "diff": {"prepared": f"would install {shown} from {', '.join(pending)}\n"},
        "repo_package_pending": pending,
    }


def names_of(names):
    """The apt module's `name`: a list, or a comma-separated string."""
    if isinstance(names, str):
        return [n.strip() for n in names.split(",") if n.strip()]
    return [str(n) for n in names or []]


def named(names):
    """The packages NAMES (a task's `name` or `pkg`) asks for by name: no version
    (pkg=1.2, apt's form), no architecture (pkg:i386), and not what is no single package's
    name (a file, a URL, a glob, a dnf group)."""
    out = []
    for name in names_of(names):
        if name.startswith("@") or "/" in name or name.endswith((".deb", ".rpm")):
            continue
        base = name.split("=", 1)[0].split(":", 1)[0].strip()
        if base and not any(c in base for c in "*?[") and base not in out:
            out.append(base)
    return out


def dnf_specs(names):
    """The specs of a dnf task's `name` that name installed packages: not a group or
    module (@), a file or URL, or a glob."""
    return [
        n
        for n in names_of(names)
        if not n.startswith("@") and "/" not in n and not any(c in n for c in "*?[")
    ]


# The arguments that only say how an install would be made: with them, an install of what
# is present does nothing. Any other (update_cache, deb, update_only) asks for more.
PRESENT_ARGS = frozenset(
    "name pkg state lock_timeout install_recommends install_weak_deps enablerepo "
    "disablerepo allow_downgrade allowerasing default_release".split()
)


def present_names(args):
    """The packages an install with ARGS only needs present, or [] when it may ask for
    more than that: every name a package's own, every argument one of PRESENT_ARGS."""
    if set(args) - PRESENT_ARGS or str(args.get("state") or "present") not in ("present", "installed"):
        return []
    asked = names_of(args.get("name") or args.get("pkg"))
    return asked if asked and named(asked) == list(dict.fromkeys(asked)) else []


def present_command(use, names):
    """A shell command listing "NAME REASON" for each installed package of NAMES: dnf's
    reason (repoquery), apt's auto or manual (apt-mark)."""
    if use != "apt":
        return shlex.join([use, *_REPOQUERY, *names])
    listed = shlex.join(["dpkg-query", "-W", "-f", "${Package} ${db:Status-Status}\n", *names])
    return f"{listed} | sed -n 's/ installed$/ manual/p'; {shlex.join(['apt-mark', 'showauto', *names])} | sed 's/$/ auto/'"


def all_present(use, names, out, automatic=False):
    """Whether OUT (present_command's) shows each of NAMES installed, on apt also as asked
    for by name (the module marks an automatic one manual; _own does it on dnf), unless
    AUTOMATIC."""
    lines = [line.split() for line in str(out or "").splitlines()]
    if use == "apt" and not automatic and any(line[1:] == ["auto"] for line in lines):
        return False
    return {line[0] for line in lines if line} >= set(names)


_REPOQUERY = ("-q", "repoquery", "--installed", "--qf", "%{name} %{reason}\n")


# A dnf spec that may hold a version (NAME-VERSION[-RELEASE[.ARCH]], NAME-EPOCH:VERSION).
VERSIONED = re.compile(r"-\d")


def rpm_names_command(specs):
    """A shell command printing one line for each of SPECS: the name of the installed package
    it means, or, where none is (a preview installs nothing), the spec itself."""
    script = 'for s; do n=$(rpm -q --qf "%{NAME}\\n" -- "$s") && echo "$n" | head -n 1 || echo "$s"; done'
    return shlex.join(["sh", "-c", script, "sh", *specs])


# The reasons dnf removes a package for when nothing needs it any more.
DEPENDENCY_REASONS = ("dependency", "weak-dependency")


def dependencies_of(repoquery_out):
    """The packages `repoquery --installed --qf '%{name} %{reason}'` lists as installed
    for another package, in order."""
    out = []
    for line in str(repoquery_out or "").splitlines():
        name, _, reason = line.strip().partition(" ")
        if reason.strip() in DEPENDENCY_REASONS and name not in out:
            out.append(name)
    return out


def owners(role, play_roles, path, root):
    """Who a task's install is for: of ROLE (the task's, None for a play's own task) and
    the roles that include it or depend on it, the ones the play applies itself
    (PLAY_ROLES) and the outermost. A play's own task counts under its file (PATH,
    relative to ROOT when under it)."""
    if role is None:
        try:
            return [Path(path).resolve().relative_to(root).as_posix()]
        except ValueError:
            return [str(path)]
    found, seen, queue = set(), set(), [role]
    while queue:
        r = queue.pop()
        if id(r) in seen:
            continue
        seen.add(id(r))
        parents = list(getattr(r, "_parents", None) or [])
        name = r.get_name(include_role_fqcn=False)
        if not parents or name in play_roles:
            found.add(name)
        queue += parents
    return sorted(found)


def noted(fact, run, who, names):
    """FACT (deepops_packages_named as the host has it) with NAMES under each of WHO,
    for RUN: another run's note is dropped."""
    kept = fact.get("names", {}) if isinstance(fact, dict) and fact.get("run") == run else {}
    out = {k: list(v) for k, v in kept.items()}
    for owner in who:
        out[owner] = sorted(set(out.get(owner, [])) | set(names))
    return {"run": run, "names": out}


def simulation_argv(args):
    """What apt-get's simulation of the install takes after its options."""
    argv = ["install"]
    if args.get("install_recommends") is not None:
        argv.append("--install-recommends" if args["install_recommends"] else "--no-install-recommends")
    if args.get("default_release"):
        argv += ["-t", str(args["default_release"])]
    return argv + names_of(args.get("name"))


# The state file without the paragraphs of `drop`: plugins/apt/paragraphs-without.awk,
# shared with roles/host_baseline.
_WITHOUT = (Path(__file__).resolve().parents[1] / "apt" / "paragraphs-without.awk").read_text()


def simulation_command(args, removals, status="/var/lib/dpkg/status"):
    """A shell command: apt-get's simulation of the install on a host without REMOVALS."""
    simulate = shlex.join(["env", "LC_ALL=C", "apt-get", "-s", "-q"])
    without = shlex.join(["awk", "-v", f"drop={' '.join(removals)}", _WITHOUT, status])
    return (
        "tmp=$(mktemp) && trap 'rm -f \"$tmp\"' EXIT && "
        f'{without} > "$tmp" && {simulate} -o "Dir::State::status=$tmp" {shlex.join(simulation_argv(args))}'
    )


# dpkg's answer for a configuration file changed on the host and in the new version
# (deepops_dpkg_conffile_option, roles/deepops_paths, where a play has no roles' defaults).
KEEP_CONFFILE = "--force-confold"


def files_argv(files, mark, simulate=False, wait=600, conffiles=KEEP_CONFFILE):
    """apt-get's command line installing the package FILES in one transaction. MARK
    (deepops_package_mark) tells the run from a person's in apt's history; WAIT
    (deepops_package_lock_timeout) is how long it waits for dpkg's lock; CONFFILES, dpkg's
    answer for a changed configuration file."""
    return (
        ["apt-get", "-q", "-y", "-o", f"{mark}=repo_package", "-o", f"DPkg::Lock::Timeout={int(wait)}"]
        + ["-o", f"Dpkg::Options::={conffiles}"]
        + ["--no-install-recommends", "--allow-downgrades"]
        + (["-s"] if simulate else [])
        + ["install", *files]
    )


def installs_of(simulation):
    """The packages apt's simulation would install or upgrade ("Inst NAME ...")."""
    return re.findall(r"(?m)^Inst (\S+)", simulation or "")


# bounded.sh's exit status for a download that did not end in time (timeout(1)'s).
TIMED_OUT = 124
# What dnf says when it is held to its cache and that lacks a package of the transaction.
CACHE_LACKS = "Some packages have invalid cache"
MOVED = "the package index changed after the install was previewed"
# The dnf module's arguments that say where packages come from, as dnf's options.
DNF_SOURCES = {"enablerepo": "--enablerepo", "disablerepo": "--disablerepo",
               "disable_excludes": "--disableexcludes", "conf_file": "--config"}  # fmt: skip


def fetch_argv(use, args, previewed, wait):
    """The command line that brings the install the module PREVIEWED with ARGS into the
    package manager's cache under bounded.sh, or [] when it brings none a repository has:
    each package at the version resolved, so nothing is resolved anew. dnf passes over
    one no repository has (a package file on the host): strict=0."""
    if use == "apt":
        specs = apt_specs(previewed.get("stdout"))
        options = ["-o", f"DPkg::Lock::Timeout={wait}", "--no-install-recommends", "--allow-downgrades"]
        return ["apt-get", "-q", "-y", *options, "install", *specs] if specs else []
    specs = dnf_transaction.install_set(previewed.get("results"))
    if use != "dnf" or not specs:
        return []
    sources = [
        f"{option}={','.join(names_of(args[name]))}" for name, option in DNF_SOURCES.items() if args.get(name)
    ]
    unchecked = ["--nogpgcheck"] if args.get("disable_gpg_check") else []
    options = ["--setopt=strict=0", "--setopt=install_weak_deps=0", "--allowerasing"]
    return ["dnf", "-q", "-y", *sources, *unchecked, *options, "install", *specs]


def apt_specs(simulation):
    """NAME=VERSION of each package apt's simulation would install or upgrade: "Inst NAME
    [OLD] (NEW ORIGIN [ARCH])", the name with its architecture where that is a foreign one."""
    return [f"{n}={v}" for n, v in re.findall(r"(?m)^Inst (\S+) (?:\[\S+\] )?\((\S+) ", simulation or "")]


def installs_in(use, result):
    """The packages an install's RESULT says it brings, by name: apt's simulation (the apt
    module's stdout, or apt-get -s), or the dnf module's transaction (its results)."""
    if use == "apt":
        return installs_of(result.get("stdout"))
    return dnf_transaction.installs(result.get("results"))


def unchecked_others(installs, names):
    """Of INSTALLS (a files transaction's install set, by name), what is none of the
    files' NAMES: packages a repository would bring."""
    return sorted(set(installs) - set(names))


def held_in(use, result, held):
    """The installed packages of HELD (shell globs) the install's RESULT upgrades,
    downgrades or removes."""
    if use == "apt":
        return held_changes(result.get("stdout"), held)
    return dnf_transaction.held_changes(result.get("results"), held)


def apt_reason(*texts):
    """Why apt refuses, from its output: the unmet dependencies it lists and its E: lines.
    Over a pty (become with a password) apt's stderr arrives on stdout and the connection's
    own notices ("Shared connection to ... closed.") on stderr, so both are read."""
    reason, in_unmet = [], False
    for line in "\n".join(t for t in texts if t).splitlines():
        if "unmet dependencies" in line:
            in_unmet = True
        elif in_unmet and not line.startswith(" "):
            in_unmet = False  # the list is the indented lines after its heading
        if in_unmet or line.startswith(("E:", "W:")):
            reason.append(line.strip())
    return " ".join(reason) or "apt gave no reason"


def refused_in(installs, patterns):
    """The INSTALLS a pattern of PATTERNS (regular expressions, from the start) matches."""
    return [name for name in installs if any(re.match(p, name.split(":", 1)[0]) for p in patterns)]


def held_owned(task_names, items, note, who):
    """The packages the task's roles (WHO) own: the ones the task names, and those the
    host's component record (ITEMS, {"package:NAME": [owners]}) or this run's note (NOTE,
    deepops_packages_named) has under one of them."""
    owned = set(named(task_names))
    for item, owners in (items or {}).items():
        if str(item).startswith("package:") and set(owners or []) & set(who):
            owned.add(str(item)[len("package:") :])
    for owner, names in ((note or {}).get("names") or {}).items():
        if owner in who:
            owned.update(names)
    return owned


def held_unowned(changed, held, owned, replaces=()):
    """The packages of CHANGED in no stack (glob of HELD) a package of OWNED is in, but
    those the install is meant to take out (REPLACES)."""
    stacks = [g for g in held if any(fnmatchcase(o, g) for o in owned)]
    return [n for n in changed if n not in replaces and not any(fnmatchcase(n, g) for g in stacks)]


def held_refusal(changed):
    return {
        "failed": True,
        "changed": False,
        "msg": (
            f"the install would upgrade or remove {', '.join(changed)}, which unattended upgrades "
            "hold back (os_updates_held_back) and no role of this task owns: their own restart "
            "would run now. Upgrade them in a maintenance window (playbooks/utilities/package-upgrade.yml), "
            "or install this from the role that owns them."
        ),
        "repo_package_held": changed,
    }


def refusal(refused, reason):
    return {
        "failed": True,
        "changed": False,
        "msg": f"the install would bring {', '.join(refused)}, which this task refuses: {reason}",
        "repo_package_refused": refused,
    }


def preview_verdict(previewed, use, refuse, reason, held, owned, replaces=()):
    """What stops a real run before it installs, from the module's own preview of the
    install (PREVIEWED, USE's), or None. A preview that failed says nothing of what the install
    brings: the run stops on it rather than install unjudged, which would bring a refused
    package (the kernel an NVIDIA install pulled, why refuse exists) or upgrade a hold."""
    if previewed.get("failed"):
        return {
            **previewed,
            "changed": False,
            "msg": (
                f"{use}'s preview of this install failed, so what it would bring is unknown and "
                f"nothing was installed: {str(previewed.get('msg', '')).strip()}"
            ),
        }
    refused = refused_in(installs_in(use, previewed), refuse)
    if refused:
        return refusal(refused, reason)
    changed = held_unowned(held_in(use, previewed, held), held, owned, replaces)
    if changed:
        return held_refusal(changed)
    return None


def with_note(done, note):
    """The module's result DONE, NOTE in its message."""
    return {**done, "msg": "; ".join(filter(None, [str(done.get("msg") or ""), note]))} if note else done


def with_removals(result, removals, simulated):
    """The preview of an install that follows removals the preview did not make."""
    rc, out, err = simulated.get("rc"), simulated.get("stdout", ""), simulated.get("stderr", "")
    if rc != 0:
        result = dict(result)
        result["msg"] = (
            f"{result.get('msg', '').strip()}; with {', '.join(removals)} removed first, as the run "
            f"does, apt still refuses: {apt_reason(out, err)}"
        )
        result["repo_package_simulation"] = {"rc": rc, "stdout": out, "stderr": err}
        return result
    installs = installs_of(out)
    return {
        "changed": bool(installs),
        "msg": f"would install {', '.join(installs) or 'nothing'} once the run removes {', '.join(removals)}",
        "diff": {"prepared": "".join(f"would install {name}\n" for name in installs)},
        "stdout": out,
        "repo_package_installs": installs,
        "repo_package_after_removal": removals,
    }


class ActionModule(ActionBase):
    _previewing = False
    _reading = False

    def _update_module_args(self, module_name, module_args, task_vars, *args, **kwargs):
        super()._update_module_args(module_name, module_args, task_vars, *args, **kwargs)
        if self._previewing:  # the module's own answer, asked before a run acts
            module_args["_ansible_check_mode"] = True
        elif self._reading:  # a read-only query: it runs in a preview too
            module_args["_ansible_check_mode"] = False

    def _lock_wait(self, task_vars):
        """deepops_package_lock_timeout, the one wait for apt's and dnf's lock."""
        return int(task_var(self._templar, task_vars, "deepops_package_lock_timeout", 600))

    def run(self, tmp=None, task_vars=None):
        del tmp
        result = super().run(task_vars=task_vars)
        task_vars = task_vars or {}
        args = dict(self._task.args)
        if "lock_timeout" in args:
            raise AnsibleActionFail(
                "repo_package: the lock wait is deepops_package_lock_timeout, not a task's"
            )
        use = args.pop("use", None) or (task_var(self._templar, task_vars, "ansible_facts", None) or {}).get(
            "pkg_mgr"
        )
        if not use:  # facts not gathered: ask the host, as ansible.builtin.package does
            facts = self._execute_module(
                module_name="ansible.legacy.setup",
                module_args={"gather_subset": ["!all"], "filter": ["ansible_pkg_mgr"]},
                task_vars=task_vars,
            )
            use = facts.get("ansible_facts", {}).get("ansible_pkg_mgr")
        if use not in MODULES:
            raise AnsibleActionFail(f"repo_package: use must be one of {', '.join(MODULES)}, not {use!r}")
        refuse, reason = list(args.pop("refuse", None) or []), args.pop("refuse_reason", "")
        replaces = list(args.pop("replaces", None) or [])
        automatic = bool(args.pop("automatic", False))
        if automatic and use != "apt":
            raise AnsibleActionFail("repo_package: automatic is apt's")
        if refuse and not reason:
            raise AnsibleActionFail("repo_package: refuse needs a refuse_reason")
        pending = list(task_var(self._templar, task_vars, "package_repos_unrefreshed", None) or [])
        removals = list(task_var(self._templar, task_vars, "host_baseline_unremoved", None) or [])
        if "files" in args:
            return self._install_files(result, args, use, task_vars)
        args["lock_timeout"] = self._lock_wait(task_vars)
        installs = str(args.get("state", "present")) not in ("absent", "removed")
        present = present_names(args)
        if present:
            read = self._low_level_execute_command(present_command(use, present), sudoable=True)
            if read.get("rc") == 0 and all_present(use, present, read.get("stdout"), automatic):
                result.update(changed=False, msg="Nothing to do", repo_package_installs=[])
                if not self._task.delegate_to:
                    self._note(result, args, use, task_vars)
                    if use != "apt":
                        self._mark(result, dependencies_of(read.get("stdout")), use, task_vars)
                return result
        held = self._held(task_vars) if installs else []
        owned = self._owned(args, task_vars) if held else set()
        previewed = {}

        def look():
            found = self._preview(use, args, task_vars)
            return found, preview_verdict(found, use, refuse, reason, held, owned, replaces)

        if installs and not self._task.check_mode:
            # Before anything is installed: the module's own answer to what the install brings,
            # from the package lists the install would read (refreshed first, if asked).
            if args.get("update_cache"):
                cache = {k: args.pop(k) for k in ("update_cache", "cache_valid_time") if k in args}
                cache["lock_timeout"] = args["lock_timeout"]
                refreshed = self._execute_module(
                    module_name=MODULES[use], module_args=cache, task_vars=task_vars
                )
                if refreshed.get("failed"):
                    result.update(refreshed)
                    return result
            previewed, stop = look()
            if stop:
                result.update(stop)
                return result
        done = self._install(use, args, previewed, look, task_vars)
        if self._task.check_mode and done.get("failed") and pending:
            done = preview(done, pending, args.get("name", []))
        elif self._task.check_mode and done.get("failed") and removals and use == "apt":
            done = with_removals(done, removals, self._simulate(args, removals))
        elif self._task.check_mode and not done.get("failed"):
            done["repo_package_installs"] = installs_in(use, done)
        refused = refused_in(done.get("repo_package_installs") or [], refuse)
        changed = []
        if self._task.check_mode:
            changed = held_unowned(held_in(use, done, held), held, owned, replaces)
        if refused:  # the preview of a run that refuses before installing
            done = {**refusal(refused, reason), "repo_package_installs": done["repo_package_installs"]}
        elif changed:
            done = {**held_refusal(changed), "repo_package_installs": done.get("repo_package_installs", [])}
        result.update(done)
        # A delegated install is another host's: its note would land in this host's fact.
        if installs and not done.get("failed") and not self._task.delegate_to:
            self._note(result, args, use, task_vars)
            if use != "apt":
                self._own(result, args, use, task_vars)
        return result

    def _preview(self, use, args, task_vars):
        """The module's own answer to what the install with ARGS would do."""
        self._previewing = True
        try:
            return self._execute_module(module_name=MODULES[use], module_args=args, task_vars=task_vars)
        finally:
            self._previewing = False

    def _install(self, use, args, previewed, look, task_vars):
        """The module's install of what it PREVIEWED, downloaded before and in time. LOOK
        previews and judges it anew, (preview, what stops it or None), where the index changed."""
        wait = self._lock_wait(task_vars)
        limit = int(task_var(self._templar, task_vars, "deepops_package_download_limit", 3600))
        argv, again = fetch_argv(use, args, previewed, wait), ""
        while argv:
            fetched = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={"argv": ["sh", "-c", BOUNDED, "bounded", str(limit), "--fetch", *argv]},
                task_vars=task_vars,
            )
            if fetched.get("rc") == TIMED_OUT:
                return {"failed": True, "changed": False, "msg": str(fetched.get("stderr", "")).strip()}
            cached = use == "dnf" and fetched.get("rc") == 0
            if cached:
                done = self._execute_module(
                    module_name=MODULES[use], module_args={**args, "cacheonly": True}, task_vars=task_vars
                )
                if CACHE_LACKS not in str(done.get("msg")):
                    return with_note(done, again)
            previewed, stop = look()
            if stop:
                return stop
            now = fetch_argv(use, args, previewed, wait)
            if not now or (now == argv and not cached):  # nothing left to bring, or its own trouble
                break
            why = MOVED if now != argv else CACHE_LACKS
            if again:
                return {"failed": True, "changed": False, "msg": f"{why}, twice: nothing was installed"}
            argv, again = now, f"{why}: previewed and downloaded once more"
        done = self._execute_module(module_name=MODULES[use], module_args=args, task_vars=task_vars)
        return with_note(done, again)

    def _own(self, result, args, use, task_vars):
        """Each named package installed as a dependency, marked installed by the user."""
        specs = dnf_specs(args.get("name") or args.get("pkg"))
        if not specs:
            return
        self._reading = True
        try:
            query = self._execute_module(
                module_name="ansible.legacy.command",
                module_args={"argv": [use, *_REPOQUERY, *specs]},
                task_vars=task_vars,
            )
        finally:
            self._reading = False
        self._mark(
            result, dependencies_of(query.get("stdout")) if query.get("rc") == 0 else [], use, task_vars
        )

    def _mark(self, result, deps, use, task_vars):
        """DEPS (installed as dependencies) marked installed by the user."""
        if not deps:
            return
        result["changed"] = True
        result["repo_package_owned"] = deps
        if self._task.check_mode:
            result.setdefault("diff", {}).setdefault("prepared", "")
            result["diff"]["prepared"] += "".join(f"would mark {d} installed by the user\n" for d in deps)
            return
        marked = self._execute_module(
            module_name="ansible.legacy.command",
            module_args={"argv": [use, "-y", "-q", "mark", "user" if use == "dnf5" else "install", *deps]},
            task_vars=task_vars,
        )
        if marked.get("rc"):
            result.update(
                failed=True, msg=f"{use} mark {', '.join(deps)}: {(marked.get('stderr') or '').strip()}"
            )

    def _install_files(self, result, args, use, task_vars):
        """`files`: the package files in one transaction."""
        files = [str(f) for f in args.pop("files") or []]
        if args or not files or not all(f.startswith("/") for f in files):
            raise AnsibleActionFail("repo_package: files is alone, a list of absolute paths")
        names = self._file_names(use, files)
        held = self._held(task_vars)
        owned = self._owned({"name": names}, task_vars)
        if use != "apt":
            return self._install_files_dnf(result, files, use, names, held, owned, task_vars)
        mark = str(task_var(self._templar, task_vars, "deepops_package_mark", None) or "DeepOps::Run")
        wait = self._lock_wait(task_vars)
        keep = task_var(self._templar, task_vars, "deepops_dpkg_conffile_option", None) or KEEP_CONFFILE
        given = {"wait": wait, "conffiles": keep}
        simulated = self._low_level_execute_command(
            shlex.join(["env", "LC_ALL=C", *files_argv(files, mark, simulate=True, **given)]), sudoable=True
        )
        out = simulated.get("stdout", "")
        if simulated.get("rc") != 0:
            reason = apt_reason(out, simulated.get("stderr", ""))
            result.update(
                failed=True, changed=False, stdout=out, msg=f"apt refuses {', '.join(files)}: {reason}"
            )
            return result
        stop = held_unowned(held_changes(out, held), held, owned)
        if stop:
            result.update(held_refusal(stop))
            return result
        actions = re.findall(r"(?m)^(?:Inst|Remv|Purg) .*", out)
        result.update(changed=bool(actions), repo_package_installs=installs_of(out))
        if actions and self._task.check_mode:
            result["diff"] = {"prepared": "".join(f"{a}\n" for a in actions)}
        elif actions:
            argv = ["env", "DEBIAN_FRONTEND=noninteractive", *files_argv(files, mark, **given)]
            done = self._execute_module(
                module_name="ansible.legacy.command", module_args={"argv": argv}, task_vars=task_vars
            )
            result.update(done)
            if done.get("failed") or done.get("rc") != 0:
                result["failed"] = True
                return result
        if not self._task.delegate_to:
            self._note(result, {"name": names}, use, task_vars)
        return result

    def _install_files_dnf(self, result, files, use, names, held, owned, task_vars):
        """`files` on dnf: the module's one transaction, previewed first for the hold and,
        where dnf checks no package file's signature, for what else it would bring."""
        unchecked = not self._localpkg_gpgcheck(use)
        args = {
            "name": files,
            "state": "present",
            "allow_downgrade": True,
            "allowerasing": True,
            "disable_gpg_check": unchecked,
        }

        def look():
            found = self._preview(use, args, task_vars)
            stop = preview_verdict(found, use, [], "", held, owned)
            others = unchecked_others(installs_in(use, found), names) if unchecked and not stop else []
            if others:
                stop = {
                    "failed": True,
                    "changed": False,
                    "msg": (
                        f"dnf checks no signature of {', '.join(files)} (localpkg_gpgcheck off), and "
                        f"the transaction would also bring {', '.join(others)} from a repository, "
                        "unchecked with them: install those first, by name"
                    ),
                }
            return found, stop

        previewed, stop = look()
        if stop:
            result.update(stop)
            return result
        if self._task.check_mode:
            result.update(previewed, repo_package_installs=installs_in(use, previewed))
        else:
            result.update(self._install(use, args, previewed, look, task_vars))
        if not result.get("failed") and not self._task.delegate_to:
            self._note(result, {"name": names}, use, task_vars)
        return result

    def _localpkg_gpgcheck(self, use):
        """Whether the host's dnf checks a package file's signature (dnf.conf(5)
        localpkg_gpgcheck, as dnf reads its configuration); True where it cannot say. Read
        by dnf's own interpreter (/usr/bin/dnf's, the system's python3): a python3 found on
        the PATH may be a virtual environment's without dnf's bindings."""
        if use != "dnf":
            return True
        probe = "import dnf; b = dnf.Base(); b.conf.read(); print(b.conf.localpkg_gpgcheck)"
        read = self._low_level_execute_command(
            shlex.join(["/usr/bin/python3", "-I", "-c", probe]), sudoable=True
        )
        return read.get("rc") != 0 or read.get("stdout", "").strip() != "False"

    def _file_names(self, use, files):
        """The packages the package FILES on the host are, read from each (dpkg-deb, rpm)."""
        names = []
        for path in files:
            argv = (
                ["dpkg-deb", "-f", path, "Package"]
                if use == "apt"
                else ["rpm", "-qp", "--nosignature", "--qf", "%{NAME}\n", path]
            )
            read = self._low_level_execute_command(shlex.join(argv), sudoable=True)
            if read.get("rc") == 0:
                names += named(read.get("stdout", "").strip())
        return names

    def _without_versions(self, names):
        """NAMES of a dnf install, each that may hold a version as the installed package's
        own name (rpm_names_command)."""
        asked = [name for name in names if VERSIONED.search(name)]
        if not asked:
            return names
        read = self._low_level_execute_command(rpm_names_command(asked), sudoable=True)
        found = str(read.get("stdout") or "").split()
        own = dict(zip(asked, found)) if read.get("rc") == 0 and len(found) == len(asked) else {}
        return list(dict.fromkeys(own.get(name, name) for name in names))

    def _note(self, result, args, use, task_vars):
        """The packages this install named, into the host's note of this run."""
        names = named(args.get("name") or args.get("pkg"))
        if use != "apt":
            names = self._without_versions(names)
        if use == "apt" and args.get("deb") and "://" not in str(args["deb"]) and not self._task.check_mode:
            names += self._file_names(use, [str(args["deb"])])
        if use != "apt" and not self._task.check_mode:
            local = [str(n) for n in names_of(args.get("name") or args.get("pkg")) if str(n).startswith("/")]
            names += self._file_names(use, [n for n in local if n.endswith(".rpm")])
        if not names:
            return
        root = Path(__file__).resolve().parents[2]
        who = owners(
            self._task._role,
            set(own_roles(self._task)),
            str(self._task.get_path()).rsplit(":", 1)[0],
            root,
        )
        fact = (task_var(self._templar, task_vars, "ansible_facts", None) or {}).get(FACT)
        facts = result.setdefault("ansible_facts", {})
        facts[FACT] = noted(fact, run_id(), who, names)

    def _held(self, task_vars):
        """os_updates_held_back: the site's, or roles/os_updates' default (the one list)."""
        if "os_updates_held_back" in task_vars:
            return [str(g) for g in task_var(self._templar, task_vars, "os_updates_held_back") or []]
        return [str(g) for g in yaml.safe_load(HELD_DEFAULTS.read_text()).get("os_updates_held_back") or []]

    def _owned(self, args, task_vars):
        """The held packages this task's roles may change (held_owned)."""
        who = owners(
            self._task._role,
            set(own_roles(self._task)),
            str(self._task.get_path()).rsplit(":", 1)[0],
            Path(__file__).resolve().parents[2],
        )
        facts = task_var(self._templar, task_vars, "ansible_facts", None) or {}
        items = ((facts.get("ansible_local") or {}).get("deepops_components") or {}).get("items")
        return held_owned(args.get("name") or args.get("pkg"), items, facts.get(FACT), who)

    def _simulate(self, args, removals):
        """apt's simulation of the install on the host without REMOVALS (read-only)."""
        command = simulation_command(args, removals)
        return self._low_level_execute_command(f"/bin/sh -c {shlex.quote(command)}", sudoable=True)
