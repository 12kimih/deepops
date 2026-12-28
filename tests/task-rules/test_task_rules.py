"""Repository-wide rules for tasks that keep `--check --diff` previews correct and safe.

1. A command/shell/script task that only reads (changed_when: false) and registers a
   result must set check_mode: false, unless its `when` skips it under --check on
   purpose (`not ansible_check_mode`). Under --check Ansible skips commands, so the
   registered result is empty and every task that reads it fails or decides wrongly.
2. A template task whose template renders a secret must set diff: false, or a
   --diff preview prints the secret. So must a copy whose content holds one or whose
   file is one by name (a private key, a kubeconfig, a token; no_log hides it as well):
   the registry cache's CA key and the admin kubeconfig were printed (2026-11 audit).
4. A play's hosts (`hosts:`, and the `hostlist` a playbook import passes) name inventory
   groups and may template only `hostlist`: they are resolved before group_vars
   load, so any other variable there silently ignores what config sets.
5. A `when` condition is a boolean: ansible-core 2.19+ fails the task on one that
   yields a number or a string (`x | length`, `x | default('')`), so it must compare
   (`| length > 0`) or cast (`| bool`).
6. Nothing from the network is used unverified: every get_url carries a checksum, and
   an archive or a package is never taken straight from a URL (unarchive src, apt deb,
   dnf name). roles/verified_download fetches with a required checksum, then unpacks.
7. Facts are read through ansible_facts (`ansible_facts.services`,
   `ansible_facts.distribution`), never as the variables Ansible also injects
   (`services`, `ansible_distribution`): injection is deprecated and goes away, and a
   condition on a name that is gone is simply never true.
8. Nothing root writes, unpacks, builds or runs lives under a world-writable directory
   (/tmp, /var/tmp, /dev/shm): a user can plant the file or tree first, or swap it
   after. Root's scratch is /var/cache/deepops.
9. No secret is on a command line: argv is readable by every user on the host (ps). That
   includes a task's `environment:`, which Ansible puts on the module's command line
   (`/bin/sh -c 'VAR=value python3 ...'`) even under no_log.
   A command takes it on stdin, from a root-only file, or from its environment.
10. Only roles/maintenance reboots, and only a playbook asks it to: a role whose change
   needs a reboot calls its reboot_request (the reboot is left pending, then done with
   the node drained), never its reboot step, ansible.builtin.reboot or a reboot command.
11. A tag on a dynamic include (include_tasks, include_role) other than `always` is
   also passed on with apply: tags on the include select only the include itself, so
   `--tags build` ran the include and none of the tasks it loads.
12. A dpkg status abbreviation (${db:Status-Abbrev}) is read through
   plugins/module_utils/dpkg_status.py (the dpkg_status and dpkg_packages filters):
   three characters, the second the package's state (installed is "?i"). Matching "ii"
   missed held packages (the Slurm version guards and the package metrics skipped
   them), and a pattern with one space after it never matched ("ii  name": a
   broken package was never rebuilt). A shell script reads the second character by position.
13. A template in a YAML value (`{{ }}`, `{% %}`) holds single backslashes once YAML is
   read: ansible-core passes its string literals to the filter as written, so `'\\1'`
   or `'\\.'` reached regex_search and match doubled (a backreference that failed the
   task, a version that never matched). Conditionals and .j2 files unescape them, so
   they do not count. For the same reason `'\n'` there stays a backslash and an n
   outside a regex: drop-in conditions joined with it became one line, a path that
   never exists, and every node skipped its binds. A loop writes lines; a
   double-quoted YAML value, whose escapes YAML reads, may hold one.
14. No task keeps Ansible's backup copy (`backup: true`) of a host file: each change
   leaves `<file>.<pid>.<date>@<time>~` beside it, never removed, so /etc fills with
   stale copies (and copies of secrets). The repository is the history; a task that
   needs the old file to roll back removes the copy itself.
15. A container sees a host path only through a bind mount (`--mount type=bind`,
   docker_container `mounts:`), never `-v`/`--volume` or `volumes:`: given a source
   that does not exist yet, those create it as an empty root-owned directory, so a file
   written later went inside it and the container never read it (the registry's
   config.yml, 2026-06 to 2026-11). A bind refuses the missing source instead.
16. A task's delegate_to never names a setting that may be empty while the task can be
   skipped: ansible-core resolves delegate_to before `when`, so the skipped task fails
   ("Empty hostname produced from delegate_to"). The driver's removal on a host with no
   Slurm controller stopped there (require_drained, 2026-11). Delegate to a value that
   falls back to a host (maintenance_slurm_delegate).
17. An inventory group is named by its name (groups['slurm-node']), never through a
   role setting that holds it (slurm_compute_group: slurm-node): a play's hosts cannot
   be templated, so overriding such a setting would move half the code and not the
   rest. config.example/inventory names the groups, the one contract.
18. deepops' own directories on a host are named once, deepops_state_dir and
   deepops_cache_dir in roles/deepops_paths: no task, default or template spells out
   /var/lib/deepops or /var/cache/deepops (41 places did, each a copy to keep in step).
19. A command that changes the host runs as change_command or change_shell
   (plugins/action), never as command or shell: Ansible skips those under --check and
   display_skipped_hosts hides the skip, so a preview reported changed=0 for changes
   the run then made (a BMC's gateway, 2026-11). command and shell are for reading
   (changed_when: false), for creates/removes, which command predicts itself, and for a
   task that runs under --check on purpose (check_mode: false). A change task's
   changed_when, failed_when and until that read its own result are guarded, since
   under --check nothing ran: `ansible_check_mode or (...)` for changed_when and until,
   `not ansible_check_mode and (...)` for failed_when. A command whose line plainly
   changes the host (kubectl apply, systemctl start, mount, dnf enable, ...) cannot
   claim to only read (changed_when: false): that hid `kubectl apply` and
   `dnf module enable` from previews and reports.
   systemd_unit, change_command and change_shell preview themselves under --check (a
   unit not installed yet included), so they never skip it with `when: not
   ansible_check_mode`: that hid 18 restarts and enables from every preview.
20. A condition (when, changed_when, failed_when, until, an assert's that) spells only
   escapes Python knows in its string literals: Jinja unescapes them there (rule 13's
   other half), so `match('^\\\\S+\\\\s')` is the regex `^\\S+\\s`, and a single `\\s`
   is an invalid escape that Python deprecates and will refuse.
21. An in-tree module that supports check mode says what it changes: it returns a
   `diff` built by plugins/module_utils/deepops_diff.py (a file's text, or the steps it
   takes). Without one --check --diff showed only "changed" for files a module would
   remove (stale_files, 2026-11), entries it would write, packages it would install.
22. A unit is started, stopped, enabled or reloaded through systemd_unit
   (plugins/action), never ansible.builtin.systemd, systemd_service or service: under
   --check a unit this run installs (a package's, a template's) does not exist yet, and
   those fail on it (fail2ban's preview failed on every node without it, 2026-11), in a
   task or a handler alike. systemd_unit runs as systemd_service and previews such a
   unit as what it would do once installed.
23. Only roles/deepops_hosts writes /etc/hosts. It assembles the file from fragments;
   another role adds its lines through `tasks_from: fragment`. A line written straight
   into /etc/hosts (the registry's, Run:ai's) was dropped by the next deploy.
24. A package listing names packages with their architecture (dpkg-query
   ${binary:Package}), never ${Package}: that drops the qualifier, so a foreign-arch copy
   (libnvidia-*:i386) is named as the native one and never removed (a driver switch left
   them, 2026-11).
25. Files are found through find_present (plugins/action), never ansible.builtin.find:
   find warns for every path not on the host, so a component's removal looking on hosts
   that never had it (prometheus' alert rules) printed a warning per host each deploy.
   find_present treats a missing path as an empty directory.
26. An in-tree module runs a command through plugins/module_utils/deepops_command.py,
   never module.run_command or subprocess: run_command takes no timeout, so a sacctmgr
   with slurmdbd gone or a stuck systemctl held the whole play (2026-11 audit).
27. A task of a module that previews itself under --check (PREVIEWING: change_command,
   systemd_unit, file, copy, template, apt, ...) has no `not ansible_check_mode` in its
   when, in any form: `not ansible_check_mode or X` hid Lmod's profile links from every
   first-install preview. A gate stays only with its reason in CHECK_GATED_OK.
28. A tempfile task sets check_mode: false, and so does the task removing what it made:
   tempfile is skipped under --check, so every later task naming its .path failed the
   preview (helm_release's authenticated install, 2026-11). Scratch is not a host change.
29. A kernel module is loaded at boot through roles/kernel_modules, never modprobe's
   persistent: that wrote /etc/modules-load.d with no diff, and the BMC role and the
   IPMI exporter each wrote the same file, so removing the exporter took the BMC's.
30. A unit's drop-in (/etc/systemd/system/<unit>.d/) is written and removed through
   systemd_dropin (plugins/action), never copy, template or file: no package ships the
   directory and copy does not make it, so job_scratch's first host failed
   ("Destination directory ... does not exist", 2026-11-22); and the restart after a
   drop-in changed needs systemd reloaded first, which the docker.socket and registry
   proxy drop-ins never did. component_record's own removal of recorded files stays.
31. A copy or template task writes into a directory that is there on every supported
   host (BASE_DIRS), that its role (or playbook) or one of the role's meta dependencies
   makes with a directory task, or that a package or source build its role names ships
   (PACKAGE_DIRS); a path written as the role's own variable is resolved. copy and
   template do not make the directory, and
   --check does not notice: the BMC's shutdown hook passed its preview and failed the
   run, systemd ships no /usr/lib/systemd/system-shutdown (2026-11-22; rule 30 was the
   same for drop-ins). A templated directory is not checked.
32. A block's `when` names no variable that a set_fact or register inside the block sets:
   the block's condition is every inner task's, evaluated again before each, so once
   the inner task sets it the rest of the block is skipped. The administrators' group
   lookup set the ID its block required to be empty, and its report of the ID never ran
   (slack_defaults, ARA 2026-11-25). Decide in a task before the block.
33. A build's parallelism (make -j, DEB_BUILD_OPTIONS parallel=, a build container's
   CPUs) is cluster_tools_lib_usable_cpus (tasks/usable_cpus.yml: the CPUs the run may
   use), never ansible_facts.processor_nproc or processor_vcpus, which count the CPUs
   and no quota, and never a bare `make -j`, which starts a job for every target: on a
   login node, the operator's capped slice and the logins beside it crawled.
34. A systemd_unit task that only looks a unit up (no state, enabled, masked or
   daemon_reload) never sets failed_when: false. A unit that is not installed is no
   failure there (its status says LoadState not-found); what failed_when false hides is
   a lookup that failed, read as not installed, so the step it guards is skipped in
   silence (roles/textfile_keep refresh, review of 2026-11-27).
35. A package is installed through repo_package (plugins/action), never apt, dnf, yum or
   package: it names what it installs for the host's record (roles/component_record,
   "named"), which is how host_baseline tells a role's package from a hand install. A
   role's packages were otherwise known only where its vars restated them, and a login
   node showed its NFS server, its database and its web server as claimed by nothing
   (2026-12-04). Removing (state absent), refreshing the index and upgrading what is
   there (name "*") stay the modules'. And an install is not skipped for what the host
   has (a registered result, the package facts): the modules install only what is
   missing, and a skipped install names nothing, so in a whole run its packages would
   leave the record. An exception stays with its reason in INSTALL_GATED_OK.
36. A task that reads from other hosts, delegated over a loop of hosts with run_once,
   is roles/peer_read's alone: a run_once task whose result is failed or unreachable
   marks every host of the play failed without counting it (ansible-core's linear
   strategy), so one host that was down stopped ingress-policy.yml, sshd.yml and
   root-access.yml everywhere, even with -l (2026-12). peer_read reads each host on its
   own and names the ones it could not read. A delegation to the controller
   (localhost) is not such a read; an exception stays with its reason in
   RUN_ONCE_PROBE_OK.
37. A unit whose StandardOutput or StandardError is truncate: or file: has exactly one
   command line. systemd opens the file again for each one (systemd.exec(5):
   "re-truncated for each command line"; file: writes from its beginning again), so an
   ExecStartPost that moved the finished file moved an empty one: neighbour-metrics
   never reported, and its service never failed (2026-12-07). A program writes its own
   file (cluster_tools.files write_atomic).
38. Which filesystem a path is on, or whether one is mounted, is read from
   ansible_facts.mount_points (roles/facts tasks_from: mounts, ansible.builtin.mount_facts),
   never from ansible_facts.mounts or a setup of the mounts subset: Ansible's own mount
   facts leave out every filesystem whose source is no device path, a tmpfs or overlay
   root (a Warewulf node's) and IBM Storage Scale's among them, so a role found no
   filesystem under /var/log/journal on such a node (2026-12-11).
39. An argv item is one word: a template that makes a list (a list, a list added to,
   a filter that returns one) is the whole argv, never an item of it. Ansible turns an
   item that is a list into its text, one word: storage_scale_client asked rpm for a
   package named "['gpfs.base', ...]", found none installed, and installed and built
   everything again on every run (2026-12-11). Join a list into one word if one is meant.
40. Whether a host is a container, whether SELinux loads a policy and whether the play
   builds a node image are decided once, in roles/deepops_paths (deepops_containerized,
   deepops_selinux, deepops_image_build); nothing else reads the selinux or
   virtualization_type facts or tests the connection for a chroot. Five roles had four
   spellings of the SELinux test, and nfs_client's ("RedHat") set a boolean on hosts
   with SELinux disabled, which refuses it (2026-12-11).
41. A `validate` command holds no `%` but its `%s`: Ansible puts the file in with
   Python's % formatting, and any other % is a directive. slurm.conf's check, a shell's
   ${conf%/*}, failed every write with "unsupported format character" while --check,
   which validates nothing, passed; the controller stayed stopped mid-upgrade
   (2026-12-11). Spell it without one (dirname), or double it.
42. In a role something includes, a block that includes another role names only its own
   role's settings in its `when`. The condition is inherited by the included role's
   tasks, and there only the including role's own defaults are seen, not those of its
   dependencies: component_record's test of deepops_component_record (deepops_paths)
   failed the end of every play whose roles did not depend on deepops_paths themselves
   (serial-console.yml, 2026-12-13). Give the include its own `when`, which stays its own.
43. No key is a word YAML 1.1 reads as true, false or null (on, off, yes, no): the key
   is then no text, and a template that names it fails. A bot round's `on:` was true,
   and the play stopped at item.on on its first deploy (2026-12-13).
44. Whether a host has a service is asked of `ansible_facts.services | services_installed`
   (plugins/filter/systemd.py): the facts also list a unit another unit only names, as
   not-found. A role stopped firewalld on every Ubuntu host that way, since fail2ban's
   unit orders itself after it, and the deploy failed (2026-12-13).
45. A role opens firewalld through roles/firewalld_open, never the firewalld module
   itself: four roles had four tests of whether the host has one, and three wrote to a
   firewalld the ingress policy had masked (2026-12-13).
46. A role leaves a host with meta end_role, never end_host: end_host ends the whole play
   for it, the play's record step too (component_record), so the host never counted as
   deployed and every deploy ran the playbook again (root_access on the break-glass host,
   2026-12-14). end_role ends the role for that host alone; a run_once after it runs on
   another host.
47. What a role decides from another host's facts (its hardware, its interfaces) it reads
   from that host in the run, through roles/peer_read, never from hostvars: hostvars
   hold another host's facts only when the run contacted it or the fact cache kept them
   (a day, plugins/cache/inventory_facts.py). A run limited with -l saw no GPUs and no
   BMC on the nodes it left out, and Prometheus stopped scraping their DCGM and IPMI
   exporters (2026-12-14). A file may read hostvars for the hosts the run has facts of
   when it asks the others with peer_read (it reads peer_read_output), or a line may take
   a variable such a file sets (PEER_READ_RESULTS). An exception stays with its reason in
   OTHER_HOST_FACTS_OK.
48. No task sets how a host is reached as a fact (ansible_connection, ansible_host,
   ansible_user, ansible_port), nor its connection or address in its vars or a block's
   (a task may log in as another user, as move-home-dirs does): a fact lasts the run,
   and Ansible keeps a local delegation's connection for the later items of a delegated
   loop.
   A node image's run once set its server local as a fact, and peer_read's loop over
   every host then read the server for each (2026-12-15). A host is reached as the
   inventory says, or as add_host makes a new one (the image's chroot); a play's vars
   may set it for the play's own hosts.
49. A loop that writes text (`{% for %}`) never walks what difference, intersect, union or
   symmetric_difference gives without sorting it: ansible-core makes them of sets, whose
   order changes from run to run, so the file changes at every deploy and restarts what
   reads it (the Alertmanagers' peers, 2026-12-24). `reject('in', ...)` or
   `select('in', ...)` keeps the list's own order.
   Nor is union used anywhere: `(a + b) | unique` is the same list in its own order. One
   written whole (`to_nice_json`) is no loop, and the site facts changed at every deploy
   (2026-12-27).
50. A list put together with `+` is parenthesised before a filter that takes the whole of
   it: `[a] + (b) | join(' ')` joins b alone, and a list plus a text fails the task (every
   deploy that made a heartbeat check, 2026-12-24).
51. A command that only reads apt's cache (apt-cache, apt-get -s) tries again when it
   fails (until): it takes no lock, so one that runs while the host's daily update
   writes the cache ends with "Cache is out of sync" (a deploy failed on it, 2026-12-24).
52. A task has systemd read its units again with systemd_unit's daemon_reload: due, never
   true, "x is changed" or systemctl daemon-reload. Asked for whether or not anything
   changed, a deploy reloaded each host some hundred times, each a run of every generator
   in which PID 1 answers nobody: 90 s where the server of a mounted share is gone. Asked
   for by this run's own change, the reload a run was cut short before never comes. due is
   systemd's own account of when it last read what is on the disk
   (plugins/module_utils/systemd_reload.py). An exception stays with its reason in
   RELOAD_OK: what it reloads for is read by a generator from where nobody can know.
53. A task with a condition never registers a name an earlier task of the same list
   registered: skipped, it registers too, and what the first one found is gone. The fetch
   --check cannot try was reported as changed, the fetch after it skipped, and the next
   step went looking for the file: the first preview of a host stopped there (2026-12-27).
54. A role that makes a closed directory below one of deepops' own (deepops_dir,
   deepops_state_dir, deepops_cache_dir) makes that one first, in an earlier task or
   loop item: Ansible gives every parent it creates the mode of the directory asked for.
   The registry's 0700 closed /opt/deepops on a new controller, and the cluster bot's
   account could not run its own Python below it (2026-12-27).
3. No expression reads the internal `vars` dictionary (`x in vars`, `vars[...]`):
   ansible-core 2.20 deprecates it and 2.24 removes it. Test `x is defined`, or use
   the vars/varnames lookups for a computed name.
"""

import ast
import functools
import re
import sys
import unittest
from pathlib import Path

import jinja2
import yaml
from jinja2 import nodes

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins" / "action"))
from systemd_dropin import UNIT_TYPES  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import (  # noqa: E402
    CHANGES,
    NESTED,
    PLAY_LISTS,
    COMMANDS,
    SERVICES,
    Scan,
    ansible_files,
    conditioned_tasks,
    in_container,
    load,
    module,
    references,
    role_var_files,
    tasks,
    text_of,
    tracked,
)

# How a change task's conditions on its own result start (rule 19).
CHECK_GUARDS = {
    "changed_when": "ansible_check_mode or ",
    "until": "ansible_check_mode or ",
    "failed_when": "not ansible_check_mode and ",
}
TEMPLATES = {"template"}
# Fetched without a fixed checksum because the file changes in place upstream, and
# checked against its publisher's signing key right after instead.
SIGNATURE_CHECKED = {"roles/package_repos/tasks/release_package_add.yml"}
URL = re.compile(r"^\s*(https?|ftp)://|^\s*git\+|^\s*\{\{[^}]*(url|_src)\b")
CONNECTION_VARS = {"ansible_connection", "ansible_host", "ansible_user", "ansible_port"}
REBOOT_STEP = "roles/maintenance/tasks/reboot.yml"
REBOOT_COMMAND = re.compile(
    r"(?:^|[;&|(]\s*|\s)(?:/\S*/)?(?:reboot|shutdown\s+(?:-r|--reboot)|systemctl\s+(?:--\S+\s+)*(?:reboot|kexec))(?=\s|$|[;&|)])",
    re.M,
)
SECRET = re.compile(
    r"\{\{[^}]*(password|(?<!no)passwd|_token|\btoken\b|secret|webhook|api_key|_pass\b|heartbeat_url|munge_key)[^}]*\}\}"
)
# A file that is a secret by its name: a private key (not a loop's item.key), a
# kubeconfig, a token, a password or credentials file, the MUNGE key.
SECRET_FILE = re.compile(
    r"(?<!item)\.key\b|private|password|passwd|secret|token|admin\.conf|kubeconfig|\.kube/config|credentials|htpasswd|munge",
    re.I,
)
MINIMUM_FILES = 200  # a scan that sees fewer has lost its way


# Rule 31: directories every supported host has (the OS base, systemd, apt or dnf).
BASE_DIRS = frozenset({
    "/etc", "/etc/default", "/etc/security", "/etc/security/limits.d", "/etc/sudoers.d", "/etc/pam.d",
    "/etc/apt/sources.list.d", "/etc/apt/preferences.d", "/etc/apt/apt.conf.d", "/etc/sysctl.d", "/etc/modprobe.d",
    "/etc/modules-load.d", "/etc/tmpfiles.d", "/etc/udev/rules.d", "/etc/logrotate.d", "/etc/cron.d",
    "/etc/profile.d", "/etc/ssh", "/etc/ssh/sshd_config.d", "/etc/rsyslog.d", "/etc/netplan", "/etc/sysconfig",
    "/etc/systemd", "/etc/systemd/system", "/etc/systemd/journald.conf.d", "/etc/ld.so.conf.d", "/etc/update-motd.d",
    "/etc/apparmor.d", "/etc/cloud/cloud.cfg.d", "/etc/X11", "/usr/share/keyrings", "/usr/lib/systemd/system",
    "/lib/systemd/system", "/root", "/opt", "/var/lib", "/usr/local", "/usr/local/bin", "/usr/local/sbin",
    "/usr/local/lib", "/usr/local/libexec", "/usr/local/share", "/tmp", "/run", "/var/run", "/usr/sbin",
    "/etc/ssh/ssh_config.d",
})  # fmt: skip
# Rule 31: a directory a package or a source build ships -> that package (or the build's
# setting), which the writing role names: it installs it, or writes only where it is.
PACKAGE_DIRS = {
    "/etc/enroot/enroot.conf.d": "enroot", "/etc/enroot/environ.d": "enroot", "/etc/enroot/hooks.d": "enroot",
    "/etc/enroot/mounts.d": "enroot", "/etc/munge": "munge", "/etc/sssd": "sssd", "/etc/polkit-1/rules.d": "polkitd",
    "/etc/nginx/conf.d": "nginx", "/etc/nginx": "nginx",
    "/etc/nginx/stream.d": "nginx",  # roles/nginx makes it, included before
    "/etc/unbound": "unbound", "/etc/NetworkManager/conf.d": "NetworkManager", "/etc/fail2ban/jail.d": "fail2ban",
    "/etc/dirsrv": "389-ds-base",
    "/etc/fail2ban/filter.d": "fail2ban", "/etc/fail2ban/action.d": "fail2ban",
    "/etc/fail2ban": "fail2ban", "/etc/fail2ban/fail2ban.d": "fail2ban",
    "/etc/dnf/plugins/post-transaction-actions.d": "python3-dnf-plugin-post-transaction-actions",
    "/etc/nhc": "nhc_configure", "/etc/nhc/scripts": "nhc_configure",
    "/usr/share/bash-completion/completions": "bash-completion",
    "/etc/security/namespace.d": "libpam-modules",
    "/etc/rpm": "rpm", "/etc/tigervnc": "tigervncserver", "/etc/warewulf": "warewulf", "/var/lib/warewulf": "warewulf",
    "/var/lib/warewulf/chroots": "warewulf",
}  # fmt: skip

# A backslash in a Python string literal that does not start a known escape. An octal
# one (\1, \2) is valid Python but never meant in a condition: it is a regular
# expression's backreference, unescaped to a control character (the kernel stream check
# of storage_scale_client compared "\x02" and refused every kernel, 2026-12).
INVALID_ESCAPE = re.compile(r"\\(?:\\|[\n'\"abfnrtvxuUN]|(.))", re.S)
CONDITION_KEYS = ("when", "changed_when", "failed_when", "until")


def condition_strings(task):
    """A task's conditions as written: its when/changed_when/failed_when/until and, for
    an assert, its that."""
    found = [task.get(key) for key in CONDITION_KEYS]
    name, args = module(task)
    if name == "assert":
        found.append(args.get("that"))
    for value in found:
        for cond in value if isinstance(value, list) else [value]:
            if isinstance(cond, str):
                yield cond


# The facts behind deepops_containerized, deepops_selinux and deepops_image_build (a
# chroot connection), read only where those are defined (rule 40).
HOST_KINDS_HOME = "roles/deepops_paths/defaults/main.yml"


def stray_percent(command):
    """Whether a validate command holds a % that is not its %s nor a doubled %%."""
    return "%" in re.sub(r"%[%s]", "", command)


HOST_KIND_FACTS = re.compile(
    r"\bansible_(?:facts\s*(?:\.\s*|\[\s*['\"]))?(?:selinux|virtualization_type)\b"
    r"|\bansible_connection\b(?!\s*:)[^\n]*\bchroot\b"  # a read, not the play setting it
)


# Filters whose result is a list (Jinja's and Ansible's).
LIST_FILTERS = {
    "list", "map", "select", "reject", "selectattr", "rejectattr", "sort", "unique",
    "flatten", "difference", "union", "intersect", "symmetric_difference", "batch", "slice",
}  # fmt: skip


def makes_list(item):
    """Whether ITEM, an argv item, is a single template whose value is a list."""
    if not isinstance(item, str):
        return False
    try:
        body = JINJA.parse(item).body
    except jinja2.TemplateSyntaxError:
        return False
    if len(body) != 1 or not isinstance(body[0], nodes.Output) or len(body[0].nodes) != 1:
        return False
    node = body[0].nodes[0]
    if isinstance(node, nodes.Add):
        return isinstance(node.left, nodes.List) or isinstance(node.right, nodes.List)
    if isinstance(node, nodes.Filter):
        return node.name in LIST_FILTERS
    return isinstance(node, nodes.List)


def invalid_escapes(cond):
    """The invalid escapes in COND's string literals (a condition is an expression)."""
    try:
        tokens = list(JINJA.lex("{{ " + cond + " }}"))
    except jinja2.TemplateSyntaxError:
        return []
    return [
        m.group(0)
        for _, kind, value in tokens
        if kind == "string"
        for m in INVALID_ESCAPE.finditer(value)
        if m.group(1) is not None
    ]


# Attributes of registered results and facts that hold a number, string or list.
VALUE_ATTRS = {
    "stdout",
    "stderr",
    "stdout_lines",
    "stderr_lines",
    "rc",
    "count",
    "files",
    "results",
    "matched",
    "msg",
    "content",
    "path",
    "size",
}
# Filters that return a boolean (the last two are plugins/filter's).
BOOL_FILTERS = {"bool", "mode_exceeds", "release_package_kept"}
JINJA = jinja2.Environment()


def not_boolean(cond):
    """True when a condition surely yields a number, string or list, never a boolean.
    ansible-core 2.19+ fails a task on such a `when`; a bare variable of unknown type
    passes (most are switches)."""
    if "{{" in cond:
        return False
    try:
        tree = JINJA.parse("{{ " + cond + " }}").body[0].nodes[0]
    except jinja2.TemplateSyntaxError:
        return False

    def value(node):
        if isinstance(node, (nodes.Compare, nodes.Test, nodes.Not)):
            return False
        if isinstance(node, (nodes.And, nodes.Or)):
            return value(node.left) or value(node.right)
        if isinstance(node, nodes.CondExpr):
            return value(node.expr1) or (node.expr2 is not None and value(node.expr2))
        if isinstance(node, nodes.Filter):
            if node.name in ("default", "d") and node.args and isinstance(node.args[0], nodes.Const):
                return not isinstance(node.args[0].value, bool) or value(node.node)
            return node.name not in BOOL_FILTERS
        if isinstance(node, nodes.Const):
            return not isinstance(node.value, bool)
        if isinstance(node, nodes.Getattr):
            return node.attr in VALUE_ATTRS
        if isinstance(node, nodes.Getitem):
            return isinstance(node.arg, nodes.Const) and node.arg.value in VALUE_ATTRS
        return isinstance(
            node, (nodes.BinExpr, nodes.UnaryExpr, nodes.List, nodes.Dict, nodes.Tuple, nodes.Concat)
        )

    return value(tree)


def rel(path):
    return path.relative_to(ROOT).as_posix()


# A command line that plainly changes the host. A task running one cannot claim to only
# read (changed_when: false): it would be skipped by --check and report "ok" when it ran.
MUTATES = re.compile(
    r"\bkubectl\s+(apply|create(?![^|]*--dry-run)|delete|patch|replace|label|annotate|taint)\b"
    r"|\bsystemctl\s+(start|stop|restart|reload|enable|disable|mask|unmask)\b"
    r"|\bu?mount\s+-"
    r"|\bdnf\b[^|;]*\b(install|remove|erase|enable|disable|reset|config-manager(?! --dump))\b"
    r"|\bapt(-get)?\s+(-\S+\s+)*(install|remove|purge)\b"
    r"|\bnvidia-smi\b[^|;]*\s-(acp|pm|e|mig|lgc|rgc|pl|rac)\b"
    r"|\b(useradd|usermod|userdel|groupadd|chown|chmod|ln\s+-s)\b"
)


def command_line(args):
    """What a command task runs: its free-form text, cmd or argv."""
    line = args.get("cmd") or args.get("argv") or args.get("_raw_params") or args.get("command") or ""
    return " ".join(map(str, line)) if isinstance(line, list) else str(line)


def template_path(path, src):
    """The role template a task renders; a `{{ var }}` src is resolved from the role defaults."""
    parts = path.relative_to(ROOT).parts
    if parts[0] != "roles":
        return None
    role = ROOT / "roles" / parts[1]
    var = re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", src)
    if var:
        defaults = role / "defaults" / "main.yml"
        src = str(
            ((yaml.safe_load(defaults.read_text()) if defaults.is_file() else None) or {}).get(
                var.group(1), ""
            )
        )
    if not src or "{{" in src:
        return None
    candidate = role / "templates" / src
    return candidate if candidate.is_file() else None


# Facts as injected variables: the fact modules' bare names, and gathered facts by
# their ansible_ prefix. Magic variables (ansible_check_mode, ansible_host...) are not
# facts and are not listed.
INJECTED = re.compile(
    r"(?<![\w.'\"\[-])(?<!filter=)(?<!filter: )(?:(?:in\s+|not\s+in\s+)(?:services|packages)\b|(?:services|packages)\["
    r"|ansible_(?:distribution|os_family|kernel|architecture|processor|memtotal_mb|memory_mb|memfree_mb|lsb"
    r"|pkg_mgr|service_mgr|devices|mounts|interfaces|default_ipv[46]|all_ipv[46]_addresses|fqdn|hostname"
    r"|nodename|machine_id|virtualization|system|python(?!_interpreter)|date_time|env|local|product|bios"
    r"|cmdline|selinux|apparmor|user_id|domain|dns|proc_cmdline|uptime_seconds|board|swaptotal_mb)\w*)"
)


# The same facts read by name from hostvars, or by a name built at run time.
INJECTED_INDIRECT = re.compile(
    r"""\[\s*['"]ansible_(?!facts\b|local\b|host\b|user\b|port\b|connection\b|become|ssh_|python_interpreter)"""
    r"""|['"]ansible_['"]?\s*[+~]"""
)


# Rule 47: another host's facts read from hostvars, directly, through a filter given a
# host's hostvars (or all of them) that reads its facts, or by selecting hosts on them.
OTHER_HOST_FACTS = re.compile(
    r"""hostvars\s*\[\s*(?!inventory_hostname\s*\]|['"]localhost['"]\s*\])[^\]]+\]\s*(?:\.\s*|\[\s*['"])ansible_facts\b"""
    r"""|selectattr\(\s*['"]value\.ansible_facts"""
    r"""|component_hosts\([^)]*\bhostvars\b"""
    r"""|hostvars\s*\[[^\]]+\]\s*\|\s*slurm_node_settings\b|hostvars\s*\|\s*slurm_threads_per_core\b"""
)
# What a peer read gave, merged with this run's facts of the others: name -> where it is set.
PEER_READ_RESULTS = {
    "slurm_nodes_local": "roles/slurm/tasks/tmp-disk.yml",
    "_prometheus_hardware": "roles/prometheus/vars/main.yml",
}
# file -> why it reads another host's facts from hostvars (rule 47)
OTHER_HOST_FACTS_OK = {
    "roles/warewulf/vars/main.yml": "the image play's own hosts, read in this run (its nodes and the image's chroot)",
}

# Rule 44: a name looked up in the service facts as they are.
LISTED_SERVICE = re.compile(r"\bin ansible_facts\.services(?!\w|\.|\s*\||\[)")


# Rule 38: Ansible's own mount facts, read or gathered.
OWN_MOUNT_FACTS = re.compile(r"ansible_facts(?:\.mounts\b|\[['\"]mounts['\"]\])|gather_subset:.*\bmounts\b")


def fact_files():
    """Everything a fact could be read in: tasks, handlers, playbooks, role variables
    and templates."""
    return ansible_files() + role_var_files() + tracked("roles/*/templates/**")


# A path under a world-writable directory, wherever it appears in a line.
WORLD_WRITABLE = re.compile(r"(?<![\w.$}-])/(?:tmp|var/tmp|dev/shm)(?:/|\b)")
# file -> why its world-writable path is not root's to trust
WORLD_WRITABLE_OK = {
    "roles/enroot_defaults/defaults/main.yml": "a per-user directory the job user owns; the prolog makes it as that user",
    "playbooks/slurm-cluster/slurm-validation.yml": "the operator's own output file, written with become: false",
    "roles/nvidia-dgx-firmware/tasks/transfer-logs.yml": "upstream DGX: fetches the dump nvsm itself wrote there",
    "roles/nvidia-dgx-firmware/tasks/clean.yml": "upstream DGX: removes that same nvsm dump",
    "roles/ai_agent_rules/tasks/present.yml": "fetched on the controller, as the operator (become: false)",
    "roles/verified_download/tasks/main.yml": "the assert that refuses these paths names them",
    "roles/slurm_paths/defaults/main.yml": "slurm_job_private_dirs names the directories Slurm makes private per job",
    "roles/user_environment_defaults/defaults/main.yml": "users' job values in the job's own /tmp; the user's tools write there",
    "roles/slurm/tasks/prolog_epilog.yml": "the assert that refuses a job value in a /tmp not private to each job names them",
    "roles/login_private_dirs/defaults/main.yml": "login_private_dirs_paths names the directories PAM makes private per login",
    "roles/local_disk/vars/main.yml": "local_tmp's use names the directories it puts on the host's own disk",
}
# file -> why it keeps Ansible's backup copy
BACKUP_OK = {
    "roles/sshd/tasks/main.yml": "puts back what sshd -t rejects, then removes the copies (always:)",
    "playbooks/k8s-cluster.yml": "the operator's own ~/.kube/config on the controller, not a host file",
}
# file -> why it changes the host through command or shell (rule 19)
UPSTREAM_DGX = "upstream DGX role, kept as NVIDIA ships it (outside ansible-lint too)"
# Modules that preview themselves under --check: a `not ansible_check_mode` in their when
# hides from the preview a change the run then makes (rule 27).
PREVIEWING = {
    "systemd_unit", "change_command", "change_shell", "repo_package", "file", "copy", "template",
    "lineinfile", "blockinfile", "replace", "assemble", "apt", "dnf", "package", "user", "group",
}  # fmt: skip
# (file, task name) -> why it stays out of the preview.
CHECK_GATED_OK = {
    ("roles/build_record/tasks/main.yml",
     "Mark the install incomplete until it is redone ({{ build_record_path | basename }})"):
        "bookkeeping of a build the preview did not run",
    ("roles/deploy_record/tasks/main.yml", "Record this deploy on the host"): "a preview deploys nothing",
    ("roles/enroot/tasks/install.yml", "Install enroot from the release packages"):
        "the package file is fetched only by the run",
    ("playbooks/generic/software.yml", "Install the vendor packages"):
        "the package file is copied to the host only by the run",
    ("roles/nvidia_cuda_toolkit/tasks/present.yml", "Generate one Lmod modulefile per CUDA minor"):
        "a modulefile reads the toolkit the run installs",
    ("roles/miniforge/tasks/present.yml", "Write the base installation's conda settings"):
        "goes into the install the run makes",
    ("roles/miniforge/tasks/present.yml", "Write the module"):
        "a modulefile reads the install the run makes",
    ("roles/internal_ca/tasks/cert.yml", "Install the certificate"):
        "the certificate is signed for the key the run creates",
    ("playbooks/utilities/retire-local-accounts.yml", "Put back the subordinate ID ranges userdel dropped"):
        "restores from the backup the run makes, after the userdel the run makes",
    ("roles/warewulf/tasks/present.yml", "Install Warewulf"):
        "the package file is fetched only by the run",
    ("roles/package_repos/tasks/repo.yml", "Refresh the package index"):
        "repo_package previews installs from an unrefreshed index (package_repos_unrefreshed)",
}  # fmt: skip
PLAIN_CHANGE_OK = {
    "roles/nvidia-dgx-firmware/tasks/check-firmware.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/clean.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/get-data.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/get-health.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/get-ib.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/get-time.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/load-image.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/transfer-logs.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx-firmware/tasks/update-firmware.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx/tasks/configure-raid.yml": UPSTREAM_DGX,
    "roles/nvidia-dgx/tasks/redhat-el8-plus.yml": UPSTREAM_DGX,
}
# file -> why a secret on its command line is acceptable
SECRET_ARGV_OK = {
    "roles/maas-controller/tasks/main.yml": "maas createadmin takes the password only as an argument; "
    "run once on the operator's own MAAS host",
}


# Rule 35.
INSTALLERS = {"apt", "dnf", "dnf5", "yum", "package"}
HOST_STATE = re.compile(
    r"\.(?:rc|stdout|stdout_lines|stat|results)\b|\bis (?:not )?(?:changed|failed|skipped)\b"
    r"|ansible_facts\.packages|_missing\b|_installed\b"
)
# (file, task): a run_once read delegated over a loop of hosts that must stop the run
# when one host cannot be read (rule 36).
RELOAD_OK = {
    ("roles/sshd/tasks/apply.yml", "Move ssh.socket to the new ports and addresses"): (
        "openssh-server's own generator makes the socket's ports of sshd_config"
    ),
    ("roles/sshd/tasks/apply.yml", "Move ssh.socket back to the previous ports and addresses"): "the same",
}
RUN_ONCE_PROBE_OK = {
    ("roles/site_secrets/tasks/main.yml", "Read the installed copies to adopt"): (
        "a secret installed on a host is adopted, never replaced: when its host cannot be"
        " read the run stops, or a new secret would be made over the installed one"
    ),
}
INSTALL_GATED_OK = {
    "roles/deepops_chrony/tasks/absent.yml": "puts systemd-timesyncd back only where chrony is taken away",
    "roles/warewulf/tasks/present.yml": "a preview has not downloaded the release RPM yet",
    "roles/tigervnc/tasks/present.yml": "tigervnc_items names the package in the record",
    "roles/quiet_install/tasks/main.yml": "installs what is missing under a start hold; its last task names all",
    "roles/storage_scale_client/tasks/install.yml": "what IBM's files require, read from the copies an install makes",
}


def installs(args):
    """Whether a package module's ARGS install something by name."""
    if not isinstance(args, dict) or str(args.get("state", "present")) in ("absent", "removed"):
        return False
    names = args.get("name") or args.get("pkg")
    if isinstance(names, str):
        names = [n.strip() for n in names.split(",")]
    return bool(args.get("deb")) or any(str(n) != "*" for n in names or [])


def lines_of(path):
    """(number, line) of a file without its comments: YAML # lines and trailing
    "  # ..." comments, and Jinja {# #}."""
    text = re.sub(
        r"\{#.*?#\}", lambda m: "\n" * m.group().count("\n"), path.read_text(errors="ignore"), flags=re.S
    )
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield number, re.sub(r"\s+#\s.*$", "", line) if path.suffix in (".yml", ".yaml") else line


# Rule 12: a pattern or a slice of a dpkg status in Ansible or Python (dpkg_status reads it).
DPKG_STATUS_BY_HAND = re.compile(
    r"""(?:match|search)\(\s*['"](?:\(\?m\))?\^?\.[a-zA-Z]"""
    r"""|(?:match|search)['"]\s*,\s*['"](?:\(\?m\))?\^?(?:\.[a-zA-Z]|rc |ii |hi |un )"""
    r"""|\[1:2\]\s*(?:==|!=|in\b)|startswith\(\s*['"](?:rc|ii|hi|un)\b|\$1\s*!?~\s*/\^\."""
)


# Filters that build or cut text with their string arguments: an escape there is meant
# as the character. A regex's escapes are the regex engine's, and a program's format
# string (dpkg-query -f, rpm --queryformat) wants the two characters, so neither counts.
TEXT_BUILDERS = {"join", "split", "replace"}
_BACKSLASH = "\x00"


def literal_escapes(text):
    """The Jinja string literals in TEXT, a template as YAML read it, that a filter
    building text (TEXT_BUILDERS) takes with a backslash escape in them (\\n, \\t, \\r):
    ansible-core passes them on as written, so they never become the character."""
    try:
        tree = jinja2.Environment().parse(text.replace("\\", _BACKSLASH))
    except jinja2.TemplateSyntaxError:
        return []
    text_args = {
        id(arg)
        for node in tree.find_all(nodes.Filter)
        if node.name in TEXT_BUILDERS
        for arg in node.args
        if isinstance(arg, nodes.Const)
    }
    return [
        "'" + const.value.replace(_BACKSLASH, "\\") + "'"
        for const in tree.find_all(nodes.Const)
        if id(const) in text_args
        and isinstance(const.value, str)
        and re.search(_BACKSLASH + "[ntr]", const.value)
    ]


@functools.cache
def handlers_with(role):
    """The handler names and topics there once ROLE is in the play: its own and those of
    the roles its meta brings."""
    found, todo, seen = set(), [role], set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for path in tracked(f"roles/{name}/handlers/*.yml", f"roles/{name}/handlers/*.yaml"):
            for handler in tasks(path):
                listen = handler.get("listen") or []
                found |= {handler.get("name"), *([listen] if isinstance(listen, str) else listen)}
        meta = ROOT / "roles" / name / "meta/main.yml"
        if meta.is_file():
            for dep in (load(meta) or {}).get("dependencies") or []:
                todo.append(dep if isinstance(dep, str) else dep.get("role") or dep.get("name"))
    return frozenset(found)


def unknown_handlers(role, walked):
    """(task name, handler) of every handler ROLE's tasks WALKED notify, by themselves or
    through restart_due, before a role that has it is in the play."""
    known, out = set(handlers_with(role)), []
    for task in walked:
        name, args = module(task)
        notified = task.get("notify") or []
        notified = [notified] if isinstance(notified, str) else list(notified)
        includes = name in ("include_role", "import_role")
        if includes and (due := (task.get("vars") or {}).get("restart_due_handler")):
            notified.append(due)
        out += [(task.get("name"), h) for h in notified if "{{" not in h and h not in known]
        if includes and "{{" not in str(args.get("name")):
            known |= handlers_with(args["name"])
    return out


class TaskRules(unittest.TestCase):
    def test_no_secret_on_a_command_line(self):
        scan, offenders = Scan(SECRET_ARGV_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                on_argv = (
                    command_line(args) + " " + str(args.get("responses", "")) if name in COMMANDS else ""
                )
                # Ansible puts a task's `environment:` on the module's command line
                # (`VAR=value python3 ...`), whatever the module, no_log or not.
                if SECRET.search(on_argv + " " + str(task.get("environment", ""))):
                    if not scan.excuse(rel(path)):
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "pass the secret on stdin or from a root-only file, never in argv")
        scan.check(self)

    def test_root_never_works_under_a_world_writable_directory(self):
        scan, offenders = Scan(WORLD_WRITABLE_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files() + role_var_files()):
            hits = [n for n, line in lines_of(path) if WORLD_WRITABLE.search(line)]
            if hits and not scan.excuse(rel(path)):
                offenders += [f"{rel(path)}:{n}" for n in hits]
        self.assertEqual(offenders, [], "use /var/cache/deepops, never /tmp, /var/tmp or /dev/shm")
        scan.check(self)

    def test_facts_through_ansible_facts(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, fact_files()):
            offenders += [
                f"{rel(path)}:{n}"
                for n, line in lines_of(path)
                if INJECTED.search(line) or INJECTED_INDIRECT.search(line)
            ]
        self.assertEqual(offenders, [], "read these through ansible_facts")
        scan.check(self)

    def test_other_hosts_facts_come_from_peer_read(self):
        """Rule 47."""
        scan, offenders = Scan(OTHER_HOST_FACTS_OK, MINIMUM_FILES), []
        for path in map(scan.seen, fact_files()):
            hits = [
                n
                for n, line in lines_of(path)
                if OTHER_HOST_FACTS.search(line) and not any(name in line for name in PEER_READ_RESULTS)
            ]
            asks = "peer_read_output" in path.read_text(errors="ignore")
            if hits and not asks and not scan.excuse(rel(path)):
                offenders += [f"{rel(path)}:{n}" for n in hits]
        self.assertEqual(offenders, [], "read other hosts' facts with include_role: peer_read")
        scan.check(self)
        for name, where in PEER_READ_RESULTS.items():
            text = (ROOT / where).read_text()
            self.assertIn("peer_read_output", text, where)
            self.assertRegex(text, rf"(?m)^\s*{name}:", where)
        for bad in (
            "{%- set mb = hostvars[node]['ansible_facts']['ansible_local']['job_scratch'] -%}",
            "{% set facts = hostvars[node].ansible_facts | default({}) %}",
            "hostvars | dict2items | selectattr('value.ansible_facts.interfaces', 'defined')",
            "registry | component_hosts(groups, exporter.component, hostvars)",
            "{{ hostvars[node] | slurm_node_settings(node) }}",
            "hostvars | slurm_threads_per_core(nodes)",
        ):
            self.assertTrue(OTHER_HOST_FACTS.search(bad), bad)
        for good in (
            "hostvars[inventory_hostname].ansible_facts",
            "hostvars['localhost'].ansible_facts.distribution",
            "hostvars[host]['ansible_host']",
            "registry | component_hosts(groups, 'x', _prometheus_hardware)",
            "peer_read_output[host]['interfaces']",
        ):
            self.assertFalse(OTHER_HOST_FACTS.search(good), good)

    def test_mounts_come_from_the_kernel(self):
        """Rule 38."""
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, fact_files()):
            offenders += [f"{rel(path)}:{n}" for n, line in lines_of(path) if OWN_MOUNT_FACTS.search(line)]
        self.assertEqual(offenders, [], "read ansible_facts.mount_points (roles/facts tasks_from: mounts)")
        scan.check(self)

    def test_a_service_is_there_when_the_host_has_its_unit(self):
        """Rule 44."""
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, fact_files()):
            offenders += [f"{rel(path)}:{n}" for n, line in lines_of(path) if LISTED_SERVICE.search(line)]
        self.assertEqual(offenders, [], "read ansible_facts.services | services_installed")
        scan.check(self)
        for bad in (
            "when: item in ansible_facts.services",
            "x: \"'a.service' not in ansible_facts.services\"",
        ):
            self.assertTrue(LISTED_SERVICE.search(bad), bad)
        for good in ("item in ansible_facts.services | services_installed",
                     "ansible_facts.services.get('a.service')", "x in ansible_facts.services | dict2items"):  # fmt: skip
            self.assertFalse(LISTED_SERVICE.search(good), good)

    def test_the_rules_see_what_they_claim(self):
        for bad in ('when: ""x.service" in services"', "{{ ansible_distribution }}", "x: packages['a']"):
            self.assertTrue(INJECTED.search(bad), bad)
        for bad in ("hostvars[h]['ansible_hostname']", "hostvars[h]['ansible_default_' + p]"):
            self.assertTrue(INJECTED_INDIRECT.search(bad), bad)
        for good in ("hostvars[h]['ansible_facts']['fqdn']", "hostvars[h]['ansible_host']",
                     "ansible_python_interpreter: /usr/bin/python3"):  # fmt: skip
            self.assertFalse(INJECTED.search(good) or INJECTED_INDIRECT.search(good), good)
        for good in ("when: '\"x\" in ansible_facts.services'", "{{ ansible_facts.distribution }}",
                     "ansible_check_mode", "ansible_facts['packages']", "Gather service facts",
                     "ansible.builtin.setup: filter=ansible_local", "filter: ansible_local"):  # fmt: skip
            self.assertFalse(INJECTED.search(good), good)
        for bad in (
            "chdir: /tmp",
            "cd /tmp && make",
            "dest: '/var/tmp/x'",
            "rm /tmp/{{ f }}",
            "src: /dev/shm/a",
        ):
            self.assertTrue(WORLD_WRITABLE.search(bad), bad)
        for good in ("PrivateTmp=true", "/var/cache/deepops/tmp", "tmpfs", "{{ x }}/tmp"):
            self.assertFalse(WORLD_WRITABLE.search(good), good)
        for bad in ("reboot", "sync\nreboot", "sleep 2 && reboot", "systemctl --no-block reboot",
                    "shutdown --reboot now", "/sbin/reboot -f"):  # fmt: skip
            self.assertTrue(REBOOT_COMMAND.search(bad), bad)
        for good in ("reboot-required", "echo rebooting later", "dmesg | grep reboot_reason"):
            self.assertFalse(REBOOT_COMMAND.search(good), good)

    def test_read_only_commands_run_under_check(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, _ = module(task)
                if (
                    name in COMMANDS
                    and str(task.get("changed_when", "")).lower() == "false"
                    and "register" in task
                    and task.get("check_mode") is not False
                    and "not ansible_check_mode" not in str(task.get("when", ""))
                ):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "add check_mode: false to these read-only tasks")
        scan.check(self)

    def test_changes_run_through_change_command(self):
        scan, offenders = Scan(PLAIN_CHANGE_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if (
                    name in ("command", "shell")
                    and str(task.get("changed_when", "")).lower() != "false"
                    and task.get("check_mode") is not False
                    and not {"creates", "removes"} & set(args)
                    and not scan.excuse(rel(path))
                ):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(
            offenders, [], "a change runs as change_command or change_shell; a read sets changed_when: false"
        )
        scan.check(self)

    def test_a_previewing_task_runs_under_check(self):
        scan, offenders = Scan(CHECK_GATED_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task, conds in conditioned_tasks(path):
                name, _ = module(task)
                text = " and ".join(conds)
                # Ansible refuses async under --check, so an async change has a twin
                # that previews it (roles/netplan apply.yml).
                if (
                    name in PREVIEWING
                    and "async" not in task
                    and re.search(r"\bnot ansible_check_mode\b", text)
                    and not scan.excuse((rel(path), task.get("name")))
                ):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(
            offenders,
            [],
            "these preview themselves: no `not ansible_check_mode` in their when (rule 27)",
        )
        scan.check(self)

    def test_a_command_gated_by_a_file_says_itself_whether_it_ran(self):
        """changed_when: true wins over creates and removes, so a task that ran nothing was a
        change on every host in every run (iocost turned off where it never was, 2026-12-26)."""
        seen, offenders = 0, []
        for path in ansible_files():
            for task, _ in conditioned_tasks(path):
                name, args = module(task)
                if name in ("command", "shell", "change_command", "change_shell") and isinstance(args, dict):
                    if "creates" in args or "removes" in args:
                        seen += 1
                        if task.get("changed_when") is True:
                            offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreater(seen, 10)
        self.assertEqual(offenders, [], "leave changed_when out")

    def test_a_touch_changes_a_file_once(self):
        """`state: touch` moves the times of a file that is there, a change in every run
        (cloud-init's switch on each host of each deploy, 2026-12-26), unless it keeps them or
        runs only after a change."""
        seen, offenders = 0, []
        for path in ansible_files():
            for task, conds in conditioned_tasks(path):
                name, args = module(task)
                if name != "file" or not isinstance(args, dict) or args.get("state") != "touch":
                    continue
                seen += 1
                keeps = args.get("modification_time") == args.get("access_time") == "preserve"
                if not keeps and not any("is changed" in c for c in conds) and "molecule" not in path.parts:
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreater(seen, 2)
        self.assertEqual(offenders, [], "access_time and modification_time: preserve")

    def test_a_read_never_runs_a_changing_command(self):
        scan, offenders = Scan(PLAIN_CHANGE_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if (
                    name in ("command", "shell")
                    and str(task.get("changed_when", "")).lower() == "false"
                    and MUTATES.search(command_line(args))
                    and not scan.excuse(rel(path))
                ):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "a command that changes the host is a change_command, not a read")

    def test_a_change_reads_its_result_only_when_it_ran(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, _ = module(task)
                register = task.get("register")
                if name not in CHANGES or not register:
                    continue
                for key, guard in CHECK_GUARDS.items():
                    value = task.get(key)
                    text = " and ".join(map(str, value)) if isinstance(value, list) else str(value or "")
                    if re.search(rf"\b{register}\s*[.\[]", text) and not text.strip().startswith(guard):
                        offenders.append(f"{rel(path)}: {task.get('name')} ({key})")
        self.assertEqual(offenders, [], "under --check nothing ran: guard these conditions as rule 19 says")
        scan.check(self)

    def test_secret_copies_hide_their_diff(self):
        scan, offenders, seen = Scan(minimum=MINIMUM_FILES), [], 0
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name != "copy":
                    continue
                files = " ".join(str(args.get(k, "")) for k in ("src", "dest"))
                if SECRET_FILE.search(files) or SECRET.search(str(args.get("content", ""))):
                    seen += 1
                    if task.get("diff") is not False and task.get("no_log") is not True:
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreater(seen, 3, "the scan finds the copies of secrets")
        self.assertEqual(offenders, [], "add diff: false to these copy tasks")
        scan.check(self)

    def test_secret_templates_hide_their_diff(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name not in TEMPLATES or task.get("diff") is False:
                    continue
                src = template_path(path, str(args.get("src", "")))
                if src and SECRET.search(src.read_text()):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "add diff: false to these template tasks")
        scan.check(self)

    def test_no_internal_vars_dictionary(self):
        pattern = re.compile(r"(?<![\w.])(?:in\s+vars\b|vars\[)")
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, fact_files()):
            offenders += [f"{rel(path)}:{n}" for n, line in lines_of(path) if pattern.search(line)]
        self.assertEqual(offenders, [], "the internal vars dictionary is deprecated")
        scan.check(self)

    def test_play_hosts_use_only_hostlist(self):
        scan, offenders = Scan(minimum=20), []
        for path in map(scan.seen, tracked("playbooks/*.y*ml", "playbooks/**/*.y*ml")):
            data = yaml.safe_load(path.read_text())
            for play in data if isinstance(data, list) else []:
                if not isinstance(play, dict):
                    continue
                values = [play.get("hosts"), (play.get("vars") or {}).get("hostlist")]
                for value in filter(None, values):
                    names = set(re.findall(r"\{\{(.*?)\}\}", str(value)))
                    code = [re.sub(r"'[^']*'|\"[^\"]*\"", "", expr) for expr in names]
                    words = {w for expr in code for w in re.findall(r"[A-Za-z_]\w*", expr)}
                    stray = words - {"hostlist", "default", "groups", "join"}
                    if stray:
                        offenders.append(f"{rel(path)}: {value}")
        self.assertEqual(offenders, [], "play hosts must be inventory groups or hostlist")
        scan.check(self)

    def test_conditions_are_boolean(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                for key in ("when", "failed_when", "changed_when", "until"):
                    conditions = task.get(key)
                    for cond in conditions if isinstance(conditions, list) else [conditions]:
                        if isinstance(cond, str) and not_boolean(cond):
                            offenders.append(f"{rel(path)}: {task.get('name')}: {key}: {cond}")
        self.assertEqual(offenders, [], "compare or cast these conditions to a boolean")
        scan.check(self)

    def test_the_condition_classifier(self):
        for cond in (
            "x | length",
            "x | default('')",
            "r.stdout",
            "r.stdout and r.stdout is version('1', '<')",
            "f['gpus']['count']",
            "x | trim | regex_search('^[0-9]+$')",
            "r.rc",
            "1 + 1",
        ):
            self.assertTrue(not_boolean(cond), cond)
        for cond in (
            "x | length > 0",
            "x | bool",
            "x is defined and x",
            "not r.stdout",
            "r.rc == 0",
            "x is regex('^a')",
            "install_dcgm",
            "a or b | bool",
            "'x' in r.stdout",
        ):
            self.assertFalse(not_boolean(cond), cond)

    def test_downloads_are_verified(self):
        scan, offenders = Scan(SIGNATURE_CHECKED, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                where = f"{rel(path)}: {task.get('name')}"
                if name == "get_url" and not args.get("checksum") and not scan.excuse(rel(path)):
                    offenders.append(f"{where}: get_url without checksum")
                source = {
                    "unarchive": args.get("src"),
                    "apt": args.get("deb"),
                    "dnf": args.get("name"),
                    "yum": args.get("name"),
                    "package": args.get("name"),
                    "pip": args.get("name"),
                }.get(name)
                for item in source if isinstance(source, list) else [source]:
                    if isinstance(item, str) and URL.search(item):
                        offenders.append(f"{where}: {name} from {item}")
                if name in COMMANDS and re.search(r"(curl|wget)\b[^|]*\|\s*(ba)?sh\b", command_line(args)):
                    offenders.append(f"{where}: a script piped from the network into a shell")
        self.assertEqual(offenders, [], "fetch through roles/verified_download (a required checksum)")
        scan.check(self)

    def test_a_large_download_is_written_where_it_goes(self):
        # get_url writes the whole file to Ansible's temporary directory first, /tmp here, which
        # is memory on some hosts: too little for an archive of many gigabytes.
        role = ROOT / "roles/verified_download/tasks/main.yml"
        fetches = [
            args for name, args in map(module, tasks(role)) if (name or "").split(".")[-1] == "get_url"
        ]
        self.assertEqual([x.get("tmp_dest") for x in fetches], ["{{ verified_download_dest | dirname }}"])

    def test_the_slurm_deploy_takes_its_targets_from_the_components(self):
        # A component playbook defaults to its own cluster target, so it acts the same
        # run alone or from slurm-cluster.yml (nfs-server.yml alone once made every node
        # an NFS server). The deploy passing a hostlist would write the target twice.
        data = yaml.safe_load((ROOT / "playbooks/slurm-cluster.yml").read_text())
        passed = [
            item["import_playbook"]
            for item in data
            if isinstance(item, dict) and "import_playbook" in item and "hostlist" in (item.get("vars") or {})
        ]
        self.assertGreater(sum(1 for i in data if isinstance(i, dict) and "import_playbook" in i), 20)
        self.assertEqual(passed, [], "give the component playbook this hostlist as its default instead")

    def test_a_loop_item_is_never_tested_for_being_defined(self):
        # In a loop item is always defined: `that: item is not defined` failed every
        # host (package_repos retired.yml). A variable NAMED by item is asked with
        # query('ansible.builtin.varnames', ...) or lookup('ansible.builtin.vars', ...).
        pattern = re.compile(r"\bitem\s+is\s+(not\s+)?defined\b")
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                _, args = module(task)
                for value in (task.get("when"), task.get("failed_when"), args.get("that")):
                    for cond in value if isinstance(value, list) else [value]:
                        if isinstance(cond, str) and pattern.search(cond):
                            offenders.append(f"{rel(path)}: {task.get('name')}: {cond}")
        self.assertEqual(offenders, [], "item is always defined in a loop; test the variable it names")
        scan.check(self)

    def test_a_looped_include_names_its_own_loop_variable(self):
        # A loop inside what a looped include runs takes item too, and Ansible warns "The
        # variable 'item' is already in use" while the inner loop hides the outer item
        # (one role's repositories looped over package_repos' repo.yml,
        # whose own loop removes legacy files, 2026-11-25). The include's loop is named.
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, _ = module(task)
                looped = any(k == "loop" or k.startswith("with_") for k in task)
                if name in ("include_tasks", "include_role") and looped:
                    if (task.get("loop_control") or {}).get("loop_var", "item") == "item":
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "a looped include sets loop_control.loop_var to a name of its own")
        scan.check(self)

    def test_tags_on_a_dynamic_include_reach_its_tasks(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name not in ("include_tasks", "include_role"):
                    continue
                tags = task.get("tags") or []
                tags = set(tags if isinstance(tags, list) else [tags]) - {"always"}
                applied = (args.get("apply") or {}).get("tags") or []
                applied = set(applied if isinstance(applied, list) else [applied])
                if tags - applied:
                    offenders.append(f"{rel(path)}: {task.get('name')}: {sorted(tags - applied)}")
        self.assertEqual(offenders, [], "pass the include's tags on with apply: {tags: [...]}")
        scan.check(self)

    def test_scripts_slurmd_runs_call_slurm_by_absolute_path(self):
        # slurmd's PATH lacks a custom slurm_install_prefix: a bare scontrol in an epilog
        # failed there, and a node with residual GPU processes was never drained.
        bare = re.compile(r"(?<![\w/${}.-])(scontrol|squeue|sinfo|sacct|scancel|srun|sbatch)\s")
        scan, offenders = Scan(minimum=10), []
        base = "roles/slurm/templates/etc/slurm"
        for path in tracked(*(f"{base}/{sub}/*" for sub in ("prolog.d", "epilog.d", "shared"))):
            scan.seen(path)
            for number, line in lines_of(path):
                code = re.sub(r"(['\"]).*?\1", "", line)  # messages may name a command
                if bare.search(code):
                    offenders.append(f"{rel(path)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], "call it as {{ slurm_install_prefix }}/bin/<command>")
        scan.check(self)

    def test_scripts_a_daemon_runs_set_the_system_path(self):
        # slurmd runs its prolog and epilog with almost no environment, and a program run
        # through timeout, xargs or env is then looked up in glibc's /bin:/usr/bin only, never
        # sbin. Each entry script exports deepops_system_path (roles/deepops_paths), written
        # out nowhere else.
        base = "roles/slurm/templates/etc/slurm"
        entries = [f"{base}/prolog.sh", f"{base}/epilog.sh", f"{base}/task-prolog.sh",
                   f"{base}/shared/bin/unkillable-step.sh", "roles/bmc/templates/bmc-cold-reboot.j2"]  # fmt: skip
        for entry in entries:
            self.assertRegex(
                (ROOT / entry).read_text(), r"(?m)^(export )?PATH=.*\{\{ deepops_system_path \}\}", entry
            )
        spelled = [
            rel(p)
            for p in tracked("roles/*/templates/**", "roles/*/files/**")
            # a Python tool cannot read a role variable; its own PATH (bot_serve) differs anyway
            if p.is_file()
            and p.suffix != ".py"
            and "/usr/sbin:/usr/bin:/sbin:/bin" in p.read_text(errors="replace")
        ]
        self.assertEqual(spelled, [], "name it as {{ deepops_system_path }}")

    def test_a_service_its_timer_runs_every_few_minutes_logs_only_what_it_did(self):
        # The NFS retry, every minute, wrote systemd's start and finish lines: about four
        # thousand a day per node, burying the journal. A periodic timer's service keeps
        # them out (LogLevelMax=notice) and its own output in (SyslogLevel=notice).
        seen, offenders = 0, []
        for timer in tracked("roles/*/templates/*.timer.j2", "roles/*/files/*.timer"):
            if not re.search(r"(?m)^OnUnit(Active|Inactive)Sec=", timer.read_text()):
                continue
            unit = re.search(r"(?m)^Unit=(\S+)\.service", timer.read_text())
            name = unit.group(1) if unit else timer.name.split(".timer")[0]
            services = [
                p for p in tracked(f"roles/*/templates/{name}.service.j2", f"roles/*/files/{name}.service")
            ]
            self.assertTrue(services, f"{rel(timer)}: no service template named {name}")
            seen += 1
            text = services[0].read_text()
            if not re.search(r"(?m)^SyslogLevel=notice$", text) or not re.search(
                r"(?m)^LogLevelMax=notice$", text
            ):
                offenders.append(rel(services[0]))
        self.assertGreaterEqual(seen, 5, "the scan finds the periodic timers")
        self.assertEqual(offenders, [], "set SyslogLevel=notice and LogLevelMax=notice in these")

    def test_a_role_ends_a_host_with_end_role(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            if not rel(path).startswith("roles/") or "/molecule/" in rel(path):
                continue
            for task in tasks(path):
                name, args = module(task)
                if name == "meta" and "end_host" in text_of(task).split():
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(
            offenders, [], "end the role for the host (meta: end_role): end_host skips the play's record"
        )
        scan.check(self)

    def test_no_task_sets_how_a_host_is_reached(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                found = set(task.get("vars") or {}) & {"ansible_connection", "ansible_host"}
                if name == "set_fact" and isinstance(args, dict):
                    found |= set(args) & CONNECTION_VARS
                if found:
                    offenders.append(f"{rel(path)}: {task.get('name')}: {sorted(found)}")
        self.assertEqual(offenders, [], "reach a host as the inventory says, or as add_host makes a new one")
        scan.check(self)

    def test_only_the_maintenance_role_reboots(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            in_role = rel(path).startswith("roles/")
            for task in tasks(path):
                where = f"{rel(path)}: {task.get('name')}"
                name, args = module(task)
                if name == "reboot" and rel(path) != REBOOT_STEP:
                    offenders.append(f"{where}: reboot module")
                if (
                    name in ("include_role", "import_role")
                    and args.get("name") == "maintenance"
                    and str(args.get("tasks_from", "")).removesuffix(".yml") == "reboot"
                    and in_role
                ):
                    offenders.append(f"{where}: a role runs the reboot step")
                if name in COMMANDS and REBOOT_COMMAND.search(command_line(args)):
                    offenders.append(f"{where}: reboot command")
        self.assertEqual(offenders, [], "ask with roles/maintenance reboot_request instead")
        scan.check(self)

    def test_the_repository_is_listed_one_way(self):
        # What the tools and tests read is what git tracks (scripts/deepops/repo_files.py).
        # Each listing its own way drifted: copies without -z split on spaces, saw files
        # deleted but not yet staged, or needed their own roles/galaxy exception; and a
        # glob of the tree judged Galaxy's roles and a peer's unfinished file.
        own = {"scripts/deepops/repo_files.py"}
        # Readers of another repository or revision, under their own git environment.
        other_repo = {"scripts/deepops/settings.py", "scripts/deepops/sensitive_guard.py"}
        # Readers of the index itself (each entry's blob, the untracked names), as a step's
        # inputs, not as the files to read.
        index_readers = {"scripts/deepops/check_cache.py", "scripts/deepops/component_source.py"}
        this = rel(Path(__file__).resolve())
        tree_glob = re.compile(
            r"\b(ROOT|ROLES|REPO)\b[^#\n]*\.(r?glob|iterdir|walk)\(|os\.walk\(\s*(ROOT|ROLES|REPO)\b"
        )
        offenders = []
        for path in tracked("*.py"):
            name = rel(path)
            if name == this or name.startswith("submodules/"):
                continue
            text = path.read_text()
            if '"ls-files"' in text and name not in own | other_repo | index_readers:
                offenders.append(f"{name}: git ls-files")
            offenders += [f"{name}:{n}: globs the tree" for n, line in enumerate(text.splitlines(), 1)
                          if tree_glob.search(line)]  # fmt: skip
        self.assertEqual(offenders, [], "list files with repo_files.tracked (tests: repo_scan.tracked)")
        self.assertGreater(len(tracked("*.py")), 50)

    def test_a_role_that_adds_a_repository_installs_with_repo_package(self):
        # package_repos adds a repository under --check without indexing it, so apt and
        # dnf did not know its packages and every first-deploy preview failed at the
        # install (Slurm, Docker, the NVIDIA stack). repo_package previews that install
        # instead; a role adding a repository installs every package through it.
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        files = [scan.seen(p) for p in ansible_files()]
        adders = set()
        for path in files:
            for task in tasks(path):
                name, args = module(task)
                if name in ("include_role", "import_role") and args.get("name") == "package_repos":
                    if args.get("tasks_from") in ("repo", "cuda", "epel") and rel(path).startswith("roles/"):
                        adders.add(rel(path).split("/")[1])
        for path in files:
            parts = rel(path).split("/")
            if (
                parts[0] != "roles"
                or parts[1] not in adders
                or parts[2] != "tasks"
                or parts[1] == "package_repos"
            ):
                continue
            for task in tasks(path):
                name, args = module(task)
                if name in ("apt", "dnf", "yum", "package") and "name" in args and not args.get("deb"):
                    if str(args.get("state", "present")) in ("present", "latest", "installed"):
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreater(len(adders), 5, "the scan finds the roles that add a repository")
        self.assertEqual(offenders, [], "install with repo_package (plugins/action/repo_package.py)")
        scan.check(self)

    def test_no_task_needs_a_python_library_for_docker(self):
        # community.docker's modules need the library docker or requests on the host. A role
        # that did not install it worked where another had: the removal of a container stopped
        # on twenty nodes, and the Slurm build had it from the registry's role alone
        # (2026-12-27). Docker's own command is there wherever Docker is (roles/docker,
        # roles/container_service tasks_from: removed).
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                short = str(name).rpartition(".")[2]
                wants = str(args.get("name", "")) if isinstance(args, dict) else ""
                if any(str(k).startswith("community.docker.") for k in task) or short.startswith("docker_"):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
                elif re.search(r"python3?-(docker|requests)\b", wants) or (
                    short == "pip" and "docker" in wants
                ):
                    offenders.append(f"{rel(path)}: {task.get('name')} (the library)")
        self.assertEqual(offenders, [], "use Docker's own command")
        scan.check(self)

    def test_a_docker_command_waits_for_docker_in_a_preview(self):
        # A preview installs nothing: on a host without Docker every task that asks it failed
        # the preview of a first deploy. Each that runs in a preview too is skipped under
        # docker_preview_installs (roles/docker) or takes any answer.
        scan, offenders, seen = Scan(minimum=MINIMUM_FILES), [], 0
        for path in map(scan.seen, ansible_files()):
            if not rel(path).startswith("roles/") or "/molecule/" in rel(path):
                continue
            for task, conds in conditioned_tasks(path):
                name, args = module(task)
                argv = args.get("argv") if isinstance(args, dict) else None
                first = argv[0] if isinstance(argv, list) and argv else argv or (args or {}).get("cmd") or ""
                if not re.match(r"(\{\{ *\[')?docker\b", str(first)) or task.get("check_mode") is not False:
                    continue
                seen += 1
                waits = re.search("docker_preview_installs|not ansible_check_mode", " ".join(conds))
                if not waits and task.get("failed_when") is not False:
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreaterEqual(seen, 5, "the scan finds the commands that ask Docker")
        self.assertEqual(offenders, [], "when: not docker_preview_installs | default(false)")
        scan.check(self)

    def test_commands_debconf_may_ask_run_noninteractive(self):
        # Without a terminal debconf falls back to its Teletype frontend and reads
        # end-of-file as "no": pam-auth-update kept hand-edited PAM files, exited 0, and
        # a node named SSSD for accounts while PAM never asked it (2026-11-23).
        asks = re.compile(
            r"\b(pam-auth-update|dpkg-reconfigure|mk-build-deps)\b"
            r"|\bapt(-get)?\s+(-\S+\s+)*(install|remove|purge|upgrade|dist-upgrade|full-upgrade)\b"
            r"|\bdpkg\s+(-\S+\s+)*(-i|--install|--configure|--purge|-P|-r|--remove)(?=\s|$)"
        )
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            if "/molecule/" in rel(path):
                continue
            for task in tasks(path):
                name, args = module(task)
                if name not in ("command", "shell", "change_command", "change_shell") or not isinstance(
                    args, dict
                ):
                    continue
                line = command_line(args)
                if not asks.search(line) or in_container(args):
                    continue
                said = (
                    "DEBIAN_FRONTEND" in line
                    or "DEBIAN_FRONTEND" in str(task.get("environment", ""))
                    or "DEBIAN_FRONTEND" in str(args.get("env", ""))
                )
                if not said:
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "environment: {DEBIAN_FRONTEND: noninteractive}")
        scan.check(self)

    def test_a_package_task_waits_for_the_package_lock_one_way(self):
        # apt and dnf give up on a held lock in a minute (lock_timeout's default), and
        # unattended-upgrades holds dpkg's for longer: enroot's removal failed on two
        # servers that way (2026-12-14). One wait for every package task, the site's.
        want = "{{ deepops_package_lock_timeout }}"
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            if "/molecule/" in rel(path):
                continue
            for task in tasks(path):
                name, args = module(task)
                if name in ("apt", "package", "dnf", "dnf5") and (
                    not isinstance(args, dict) or args.get("lock_timeout") != want
                ):
                    offenders.append(f'{rel(path)}: {task.get("name")}: lock_timeout: "{want}"')
                if name == "repo_package" and isinstance(args, dict) and "lock_timeout" in args:
                    offenders.append(f"{rel(path)}: {task.get('name')}: repo_package applies it itself")
        self.assertEqual(offenders, [])
        scan.check(self)

    def test_only_host_baseline_sets_kernel_settings(self):
        # A sysctl written straight to a file was undone at boot by a later file (a hand
        # line in /etc/sysctl.conf) while the running value looked right; the shared
        # task writes the role's file, which boot applies last, and checks the value.
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                if module(task)[0] == "sysctl" and rel(path) != "roles/host_baseline/tasks/sysctl.yml":
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "include_role host_baseline, tasks_from: sysctl")
        scan.check(self)

    def test_no_backup_copies_of_host_files(self):
        scan, offenders = Scan(BACKUP_OK, MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                args = module(task)[1]
                if isinstance(args, dict) and str(args.get("backup", "")).lower() in ("true", "yes"):
                    if not scan.excuse(rel(path)):
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "drop backup: true; the repository is the file's history")
        scan.check(self)

    def test_a_loop_that_writes_keeps_one_order(self):
        walks = re.compile(r"\{%-?\s*for\s[^%]*?\sin\s([^%]*?)(?:\sif\s[^%]*)?-?%\}")
        sets = re.compile(r"\|\s*(?:difference|intersect|union|symmetric_difference)\(")
        offenders = []
        for path in ansible_files() + tracked("roles/*/templates/*"):
            for over in walks.findall(path.read_text(errors="replace")):
                found = list(sets.finditer(over))
                if found and not re.search(r"\|\s*sort\b", over[found[-1].end() :]):
                    offenders.append(f"{rel(path)}: {over.strip()}")
        self.assertEqual(offenders, [], "sort it, or use reject('in', ...) or select('in', ...)")

    def test_a_sum_of_lists_is_joined_whole(self):
        joined = re.compile(r"\]\s*\+\s*(?:\([^()]*\)|\[[^\][]*\]|[\w.]+)\s*\|\s*join\(")
        self.assertRegex("{{ [a] + ([] if b else [c]) | join(' ') }}", joined)
        self.assertNotRegex("{{ ([a] + ([] if b else [c])) | join(' ') }}", joined)
        offenders = []
        for path in ansible_files() + tracked("roles/*/templates/*"):
            text = path.read_text(errors="replace")
            offenders += [f"{rel(path)}: {found.group()}" for found in joined.finditer(text)]
        self.assertEqual(offenders, [], "parenthesise the sum before the filter")

    def test_containers_see_host_paths_only_through_binds(self):
        run_volume = re.compile(r"\b(docker|podman)\b[^\n]*\brun\b[^\n]*\s(-v|--volume)(\s|=)")
        # In one argv list with docker or podman: awk -v and the like are no container.
        argv_volume = re.compile(r"""\[[^\]]*["'](?:docker|podman)["'][^\]]*["'](?:-v|--volume)["']""")
        offenders, scan = [], Scan(minimum=MINIMUM_FILES)
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name == "docker_container" and isinstance(args, dict) and "volumes" in args:
                    offenders.append(f"{rel(path)}: {task.get('name')}: volumes:")
        texts = [
            p
            for p in tracked("roles", "playbooks", "scripts", "tests")
            if p.suffix in (".yml", ".yaml", ".j2", ".sh", ".py", ".service")
        ]
        for path in texts:
            if path == Path(__file__).resolve():
                continue
            text = path.read_text(errors="replace")
            offenders += [f"{rel(path)}: {m.group(0)[:80]}" for m in run_volume.finditer(text)]
            if path.suffix == ".py":
                offenders += [f"{rel(path)}: {m.group(0)[:80]}" for m in argv_volume.finditer(text)]
        scan.check(self)
        self.assertEqual(offenders, [], "bind with --mount type=bind,src=,dst= (docker_container: mounts:)")

    def test_deepops_directories_are_named_once(self):
        literal = re.compile(r"/var/(lib|cache)/deepops\b")
        offenders, scan = [], Scan(minimum=MINIMUM_FILES)
        for path in map(scan.seen, tracked("roles/**/*.yml", "roles/**/*.j2", "playbooks/**/*.yml")):
            r = rel(path)
            if r == "roles/deepops_paths/defaults/main.yml" or "/molecule/" in r:
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if literal.search(line) and not line.lstrip().startswith("#"):
                    offenders.append(f"{r}:{n}")
        scan.check(self)
        self.assertEqual(offenders, [], "name them through deepops_state_dir / deepops_cache_dir")

    def test_a_skippable_task_never_delegates_to_an_empty_host(self):
        # Ansible resolves delegate_to before when (TaskExecutor._calculate_delegate_to),
        # so a task its own or an enclosing block's condition skips still fails on a
        # target that resolves to nothing: a setting whose default may render empty ("" or
        # a `default('')` fallback), or any value the conditions test (they would not
        # unless it can be missing). Such a target falls back to omit, or the tasks go
        # into an include its condition gates.
        maybe_empty, settings = set(), {}
        for path in role_var_files():
            for key, value in (yaml.safe_load(path.read_text()) or {}).items():
                settings[key] = value
                if value == "" or (
                    isinstance(value, str) and re.search(r"default\(\s*(''|\"\")\s*\)\s*\}\}\s*$", value)
                ):
                    maybe_empty.add(key)

        # and a setting that may render one of them (internal_ca's target, its host or
        # localhost), but by a fallback that is a host (`x or inventory_hostname`)
        def renders_one(value):
            fallback = re.search(r"\bor\s+[\w.]+\s*\}\}\s*$", str(value))
            return not fallback and references({"value": value}) & maybe_empty

        while more := {k for k, v in settings.items() if k not in maybe_empty and renders_one(v)}:
            maybe_empty |= more
        # (file, task): an assert earlier stops on an empty host first (cert.yml includes
        # ca.yml, which asserts internal_ca_host, before it signs).
        asserted = {
            ("roles/internal_ca/tasks/ca.yml", "Make the CA certificate"),
            ("roles/internal_ca/tasks/cert.yml", "Sign the certificate"),
            ("roles/nginx-docker-registry-cache-client/tasks/present.yml", "Read the proxy's CA certificate from the cache host"),
        }  # fmt: skip
        offenders, scan = [], Scan(asserted, minimum=MINIMUM_FILES)
        for path in map(scan.seen, ansible_files()):
            for task, conditions in conditioned_tasks(path):
                target = str(task.get("delegate_to") or "")
                # omit, or a fallback that is a host even for an empty value
                if not conditions or "{{" not in target or "omit" in target:
                    continue
                if re.search(r"default\(\s*\w+\s*,\s*true\s*\)", target):
                    continue
                named = references({"delegate_to": target}) - {"groups", "machines", "first", "hostvars"}
                tested = references({"when": conditions})
                if not (named & maybe_empty or named & tested):
                    continue
                if scan.excuse((rel(path), task.get("name"))):
                    continue
                offenders.append(f"{rel(path)}: {task.get('name')}: {target}")
        scan.check(self)
        self.assertEqual(offenders, [], "a skipped task's target is resolved all the same: fall back to omit")

    def test_reads_from_other_hosts_go_through_peer_read(self):
        offenders, scan = [], Scan(RUN_ONCE_PROBE_OK, minimum=MINIMUM_FILES)
        for path in map(scan.seen, ansible_files()):
            if rel(path).startswith("roles/peer_read/"):
                continue
            for task in tasks(path):
                looped = "loop" in task or any(key.startswith("with_") for key in task)
                target = str(task.get("delegate_to") or "").strip()
                if not (task.get("run_once") and target and looped) or target in ("localhost", "127.0.0.1"):
                    continue
                if scan.excuse((rel(path), task.get("name"))):
                    continue
                offenders.append(f"{rel(path)}: {task.get('name')}: delegate_to {target}")
        scan.check(self)
        self.assertEqual(offenders, [], "read other hosts with include_role: peer_read")

    def test_no_handler_includes_a_role(self):
        # ansible-core refuses include_role in a handler, also through an included task
        # file, and only when the handler runs: a reboot request there failed on the
        # rare run that needed it. Act on the registered result in a task instead.
        offenders = []
        for path in tracked("roles/*/handlers/*.yml", "roles/*/handlers/*.yaml"):
            role_tasks = path.parents[1] / "tasks"
            for task in tasks(path):
                name, args = module(task)
                where = f"{rel(path)}: {task.get('name')}"
                if name in ("include_role", "import_role"):
                    offenders.append(where)
                elif name in ("include_tasks", "import_tasks"):
                    target = args.get("file", args.get("_raw_params", ""))
                    included = role_tasks / str(target)
                    if included.is_file() and any(
                        module(t)[0] in ("include_role", "import_role") for t in tasks(included)
                    ):
                        offenders.append(f"{where}: through {target}")
        self.assertEqual(offenders, [], "a handler cannot include a role")

    def test_a_notified_handler_is_known_by_then(self):
        # ansible-core looks a handler up when a task notifies it, which is only when the
        # task changes something: a name no handler has, or one of a role included further
        # down, passes every converged run and ends the first that has a change to make.
        offenders = []
        for path in sorted(tracked("roles/*/tasks/*.yml", "roles/*/tasks/*.yaml")):
            if rel(path).startswith("roles/galaxy/"):
                continue
            for name, handler in unknown_handlers(path.parents[1].name, tasks(path)):
                offenders.append(f"{rel(path)}: {name}: {handler}")
        self.assertEqual(offenders, [], "no handler of that name is there when it is notified")

    def test_an_unknown_handler_is_found(self):
        late = [
            {
                "name": "due",
                "include_role": {"name": "restart_due"},
                "vars": {"restart_due_handler": "Reload nginx"},
            },
            {"name": "nginx", "include_role": {"name": "nginx"}},
            {"name": "conf", "template": {}, "notify": "Reload nginx"},
            {"name": "typo", "template": {}, "notify": ["Reload nginxs"]},
        ]
        self.assertEqual(
            unknown_handlers("web_gateway", late), [("due", "Reload nginx"), ("typo", "Reload nginxs")]
        )

    def test_script_output_loops_drop_blank_lines(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            found = list(tasks(path))
            registered = {t.get("register") for t in found if module(t)[0] == "script" and t.get("register")}
            for task in found:
                loop = str(task.get("loop", ""))
                for var in registered:
                    if re.search(rf"\b{re.escape(var)}\.stdout_lines\b", loop) and "select" not in loop:
                        offenders.append(f"{rel(path)}: {task.get('name')}: loops over {var}.stdout_lines")
        self.assertEqual(offenders, [], "filter the lines: | map('trim') | select | list")
        scan.check(self)

    def test_dpkg_status_is_read_by_the_package_state(self):
        wanted = re.compile(r"""\^ii\b|\^\[[a-z]+\]i\b|['"]ii['" ]|match\(['"]\[[a-z]+\]i['"]""")
        offenders = []
        for path in [*tracked("roles"), *tracked("plugins"), *tracked("playbooks")]:
            if rel(path) == "plugins/module_utils/dpkg_status.py":  # the reader itself
                continue
            if path.suffix in ("", ".yml", ".sh", ".j2", ".py") and "molecule" not in path.parts:
                text = path.read_text(errors="ignore")
                if "Status-Abbrev" in text or "dpkg-query" in text:
                    offenders += [f"{rel(path)}: {m.group(0)}" for m in wanted.finditer(text)]
                    offenders += [f"{rel(path)}: {m.group(0)}" for m in DPKG_STATUS_BY_HAND.finditer(text)]
        self.assertEqual(offenders, [], "read it with dpkg_packages / dpkg_status (rule 12)")

    def test_the_dpkg_status_rule_sees_the_readings_it_replaced(self):
        for old in ("stdout is search('(?m)^.i ondemand ')", "stdout | default('') is match('.i')",
                    "stdout[1:2] == 'i'", "reject('match', '.n')", "select('match', '^rc ')",
                    'ln.startswith("rc")', "awk '$1 ~ /^.i/ {print $2}'"):  # fmt: skip
            self.assertRegex(old, DPKG_STATUS_BY_HAND)

    def test_inventory_groups_are_named_not_held_in_settings(self):
        inventory = (ROOT / "config.example" / "inventory").read_text()
        groups = set(re.findall(r"^\[([\w.-]+?)(?::children)?\]", inventory, re.M)) - {"all"}
        self.assertIn("slurm-node", groups, "config.example/inventory lost its groups")
        scan, offenders = Scan(minimum=50), []
        for path in map(scan.seen, role_var_files()):
            data = yaml.safe_load(path.read_text()) or {}
            for key, value in data.items() if isinstance(data, dict) else ():
                if isinstance(value, str) and value.strip() in groups:
                    offenders.append(f"{rel(path)}: {key}: {value}")
        self.assertEqual(offenders, [], "name the group itself (groups['<name>']), see rule 17")
        scan.check(self)

    def test_files_are_found_through_find_present(self):
        offenders = []
        for path in ansible_files():
            if rel(path).startswith("roles/nvidia-dgx"):
                continue
            offenders += [f"{rel(path)}: {t.get('name')}" for t in tasks(path) if module(t)[0] == "find"]
        self.assertEqual(offenders, [], "use find_present (plugins/action/find_present.py)")

    def test_package_listings_name_the_architecture(self):
        offenders = [
            f"{rel(path)}:{number}"
            for path in ansible_files()
            if not rel(path).startswith("roles/nvidia-dgx")
            for number, line in lines_of(path)
            if "dpkg-query" in path.read_text() and "${Package}" in line
        ]
        self.assertEqual(offenders, [], "use ${binary:Package}, which keeps :i386")

    def test_builds_run_as_many_jobs_as_the_run_may_use(self):
        counted = re.compile(r"processor_(?:nproc|vcpus|count|cores)\b|\bmake\b[^\n]*?(?<![\w-])-j(?![\w{])")
        offenders = [
            f"{rel(path)}:{number}: {line.strip()}"
            for path in ansible_files() + tracked("roles/*/templates/**")
            if "molecule" not in path.parts and not rel(path).startswith("roles/nvidia-dgx")
            for number, line in lines_of(path)
            if counted.search(line)
        ]
        self.assertEqual(offenders, [], "use cluster_tools_lib_usable_cpus, see rule 33")

    def test_only_deepops_hosts_writes_etc_hosts(self):
        offenders = []
        for path in ansible_files():
            if rel(path).startswith(("roles/deepops_hosts/", "roles/nvidia-dgx")):
                continue
            for task in tasks(path):
                _, args = module(task)
                target = str(args.get("path") or args.get("dest") or "")
                if target in ("/etc/hosts", "{{ hosts_file }}"):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "add lines through deepops_hosts tasks_from: fragment")

    def test_units_go_through_systemd_unit(self):
        offenders = []
        for path in ansible_files():
            if rel(path).startswith("roles/nvidia-dgx"):
                continue  # NVIDIA's DGX roles are kept as shipped
            offenders += [f"{rel(path)}: {t.get('name')}" for t in tasks(path) if module(t)[0] in SERVICES]
        self.assertEqual(offenders, [], "use systemd_unit (plugins/action/systemd_unit.py)")

    def test_drop_ins_go_through_systemd_dropin(self):
        dropin = re.compile(rf"/[^/]+\.(?:{UNIT_TYPES})\.d(?:/|$)")
        reference = re.compile(r"\{\{\s*(\w+)\s*(\|\s*dirname\s*)?\}\}")

        def resolved(text, names):
            for _ in range(5):
                found = reference.search(text)
                if not found or found.group(1) not in names:
                    break
                value = resolved(str(names[found.group(1)]), names)
                value = str(Path(value).parent) if found.group(2) else value
                text = text[: found.start()] + value + text[found.end() :]
            return text

        @functools.cache
        def role_vars(file):  # each role's, once: every file of the role reads them
            return (yaml.safe_load(file.read_text()) or {}) if file.exists() else {}

        offenders, seen = [], 0
        for path in ansible_files():
            if rel(path).startswith(("roles/nvidia-dgx", "roles/component_record/")):
                continue  # NVIDIA's DGX roles are kept as shipped; recorded files go by kind
            names = {}
            if rel(path).startswith("roles/"):
                for part in ("defaults", "vars"):
                    names.update(role_vars(ROOT / "roles" / rel(path).split("/")[1] / part / "main.yml"))
            for task in tasks(path):
                name, args = module(task)
                if name == "systemd_dropin":
                    seen += 1
                elif isinstance(args, dict):
                    # The target, and what a loop gives it (item, item.dest under a prefix)
                    target = str(args.get("dest") or args.get("path") or "")
                    items = task.get("loop") if isinstance(task.get("loop"), list) else []
                    values = [v for i in items for v in (i.values() if isinstance(i, dict) else [i])]
                    hits = [v for v in [target, *values] if dropin.search(f"{resolved(target, names)}/{v}")]
                    if hits:
                        offenders.append(f"{rel(path)}: {task.get('name')} ({resolved(str(hits[0]), names)})")
        self.assertEqual(offenders, [], "write or remove a drop-in with systemd_dropin (rule 30)")
        self.assertGreaterEqual(seen, 9, "the scan finds the systemd_dropin tasks")

    def test_a_written_file_has_its_directory(self):
        scan, offenders, used, seen = Scan(minimum=MINIMUM_FILES), [], set(), 0

        def owner(path):
            parts = rel(path).split("/")
            return "/".join(parts[:2]) if parts[0] == "roles" else rel(path)

        # A role's own variables with a literal value, so a path written as one is checked.
        values = {}
        for var_file in role_var_files():
            data = yaml.safe_load(var_file.read_text()) or {}
            values.setdefault(owner(var_file), {}).update(
                {k: v for k, v in data.items() if isinstance(v, str)}
            )

        def resolve(where, text):
            for _ in range(5):
                text = re.sub(
                    r"\{\{\s*(\w+)\s*(\|\s*dirname\s*)?\}\}",
                    lambda m: (
                        (lambda v: v.rsplit("/", 1)[0] if m.group(2) and v else v)(
                            values.get(where, {}).get(m.group(1), m.group(0))
                        )
                        or m.group(0)
                    ),
                    text,
                )
            return text

        made, text = {}, {}
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name == "file" and str(args.get("state")) == "directory":
                    made_path = str(args.get("path", args.get("dest", "")))
                    items = task.get("loop", task.get("with_items"))
                    items = items if isinstance(items, list) else []
                    if made_path == "{{ item }}":
                        paths = items
                    elif made_path == "{{ item.path }}":
                        paths = [i.get("path", "") for i in items if isinstance(i, dict)]
                    else:
                        paths = [made_path]
                    made.setdefault(owner(path), set()).update(resolve(owner(path), str(p)) for p in paths)
            text[owner(path)] = text.get(owner(path), "") + path.read_text()
        # A role's meta dependencies run first: what they make is there too.
        deps = {}
        for meta in tracked("roles/*/meta/main.yml"):
            listed = (yaml.safe_load(meta.read_text()) or {}).get("dependencies") or []
            deps[owner(meta)] = [f"roles/{d['role'] if isinstance(d, dict) else d}" for d in listed]

        def closure(where, seen_roles=None):
            seen_roles = seen_roles if seen_roles is not None else set()
            if where in seen_roles:
                return set()
            seen_roles.add(where)
            out = set(made.get(where, set()))
            for dep in deps.get(where, []):
                out |= closure(dep, seen_roles)
            return out

        for path in ansible_files():
            for task in tasks(path):
                name, args = module(task)
                dest = resolve(owner(path), str(args.get("dest", "")))
                if name not in ("copy", "template") or not dest.startswith("/"):
                    continue
                parent = dest.rstrip("/").rsplit("/", 1)[0] or "/"
                if "{{" in parent:
                    continue
                seen += 1
                there = closure(owner(path))
                if parent in BASE_DIRS or parent in there or dest in there:  # dest: a directory copied into
                    continue
                package = PACKAGE_DIRS.get(parent)
                if package and package in text[owner(path)]:
                    used.add(parent)
                    continue
                offenders.append(f"{rel(path)}: {task.get('name')}: {parent}")
        self.assertGreater(seen, 60, "the scan finds the copy and template tasks")
        self.maxDiff = None
        self.assertEqual(
            offenders, [], "make the directory first, or name the package that ships it (rule 31)"
        )
        self.assertEqual(sorted(set(PACKAGE_DIRS) - used), [], "PACKAGE_DIRS entries no task needs any more")
        scan.check(self)

    def test_scratch_exists_in_a_preview(self):
        scan, offenders, seen = Scan(minimum=MINIMUM_FILES), [], 0
        for path in map(scan.seen, ansible_files()):
            found = list(tasks(path))
            made = {t.get("register") for t in found if module(t)[0] == "tempfile"}
            for task in found:
                name, args = module(task)
                removes = (
                    name == "file"
                    and str(args.get("state")) == "absent"
                    and any(f"{r}.path" in str(args.get("path", "")) for r in made if r)
                )
                if name == "tempfile" or removes:
                    seen += 1
                    if task.get("check_mode") is not False:
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertGreaterEqual(seen, 4, "the scan finds the tempfile tasks and their removals")
        self.assertEqual(offenders, [], "set check_mode: false (rule 28)")
        scan.check(self)

    def test_kernel_modules_load_at_boot_one_way(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                name, args = module(task)
                if name == "modprobe" and "persistent" in args:
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "include roles/kernel_modules (rule 29)")
        scan.check(self)

    def test_firewalld_is_opened_one_way(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                if module(task)[0] == "firewalld" and not rel(path).startswith("roles/firewalld_open/"):
                    offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "include roles/firewalld_open (rule 45)")
        scan.check(self)

    def test_modules_run_commands_bounded(self):
        spawn = {"run", "Popen", "call", "check_call", "check_output"}
        offenders = []
        for path in tracked("roles/*/library/*.py", "plugins/modules/*.py", "plugins/module_utils/*.py"):
            rel = path.relative_to(ROOT).as_posix()
            # path_placement's one command is waited for with a bound of its own, and left
            # where the kernel holds it past SIGKILL: run()'s timeout waits for it then.
            if rel.startswith(("roles/nvidia-dgx", "roles/galaxy/")) or rel.endswith(
                ("/deepops_command.py", "/path_placement.py")
            ):
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                f = node.func
                unbounded = f.attr == "run_command" or (
                    f.attr in spawn
                    and isinstance(f.value, ast.Name)
                    and f.value.id == "subprocess"
                    and not any(k.arg == "timeout" for k in node.keywords)
                )
                if unbounded:
                    offenders.append(f"{rel}:{node.lineno}")
        self.assertEqual(offenders, [], "run commands with deepops_command.run (rule 26)")

    def test_modules_say_what_they_change(self):
        offenders = []
        for path in tracked("roles/*/library/*.py", "plugins/modules/*.py"):
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text()
            if rel.startswith("roles/nvidia-dgx") or "supports_check_mode=True" not in text:
                continue
            if set(re.findall(r"\bchanged=(\w+)", text)) == {"False"}:
                continue  # it measures and never changes the host
            if not re.search(
                r"^from ansible\.module_utils import .*\bdeepops_diff\b", text, re.M
            ) or not re.search(r'\bdiff=|\["diff"\]', text):
                offenders.append(rel)
        self.assertEqual(offenders, [], "return diff=deepops_diff.text(...) or .actions(...) when changed")

    def test_ansible_managed_only_in_a_template(self):
        # ansible_managed is defined for the template module's source alone: in a copy's
        # content (or any other module's arguments) it is undefined and fails the task at
        # run time, which lint and the syntax check never see (ARA 219, 2026-11-23). A role
        # variable that holds it fails the same way where a task writes it (ARA 842).
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in tracked("roles/*/defaults/*.yml", "roles/*/vars/*.yml"):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if re.match(r"[^#]*\bansible_managed\b", line):
                    offenders.append(f"{rel(path)}:{number}")
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                for key, value in task.items():
                    if key.endswith("template") or key in ("name", "when", "tags"):
                        continue
                    if re.search(r"\bansible_managed\b", str(value)):
                        offenders.append(f"{rel(path)}: {task.get('name')} ({key})")
        self.assertEqual(offenders, [], "put the header in a template's source file")
        scan.check(self)

    def test_conditions_spell_only_known_escapes(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                for cond in condition_strings(task):
                    if invalid_escapes(cond):
                        offenders.append(f"{rel(path)}: {task.get('name')}: {cond[:80]}")
        self.assertEqual(offenders, [], "double the backslash: a condition's string literals are unescaped")
        scan.check(self)
        self.assertEqual(invalid_escapes(r"x is match('^[^@\s]+$')"), [r"\s"])
        self.assertEqual(invalid_escapes(r"x is match('^[^@\\s]+\t$')"), [])
        self.assertEqual(invalid_escapes(r"x | regex_replace(r, '\2') == y"), [r"\2"])
        self.assertEqual(invalid_escapes(r"x | regex_replace(r, '\\2') == y"), [])

    def test_host_kinds_are_decided_in_deepops_paths(self):
        files = (
            ansible_files() + role_var_files() + tracked("roles/*/templates/**", "roles/*/molecule/**/*.yml")
        )
        offenders = [
            f"{rel(path)}:{n}"
            for path in files
            if rel(path) != HOST_KINDS_HOME
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if HOST_KIND_FACTS.search(line)
        ]
        self.assertEqual(
            offenders,
            [],
            f"use deepops_containerized, deepops_selinux or deepops_image_build ({HOST_KINDS_HOME}, rule 40)",
        )
        for read in ("ansible_facts.selinux.status", "ansible_selinux", "ansible_facts['virtualization_type']",
                     "ansible_virtualization_type", "(ansible_facts.selinux | default({}))",
                     "(ansible_connection | default('')) is search('chroot')"):  # fmt: skip
            self.assertRegex(read, HOST_KIND_FACTS)
        for other in (
            "deepops_selinux",
            "sshd_selinux",
            "ansible_facts.virtualization_role",
            "selinux_tools",
            "ansible_connection | default('ssh') == 'local'",
            "ansible_connection: community.general.chroot",
        ):
            self.assertNotRegex(other, HOST_KIND_FACTS)

    def test_an_argv_item_is_one_word(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                _, args = module(task)
                argv = args.get("argv") if isinstance(args, dict) else None
                for item in argv if isinstance(argv, list) else []:
                    if makes_list(item):
                        offenders.append(f"{rel(path)}: {task.get('name')}: {str(item)[:80]}")
        self.assertEqual(offenders, [], "make the whole argv the list (rule 39)")
        scan.check(self)
        for listy in ("{{ a + [b] }}", "{{ [a, b] }}", "{{ x | map('quote') | list }}", "{{ [a] + b }}"):
            self.assertTrue(makes_list(listy), listy)
        for word in (
            "{{ x | join(',') }}",
            "{{ a ~ b }}",
            "{{ x }}",
            "a{{ x | list }}",
            "{{ x | first }}",
            5,
        ):
            self.assertFalse(makes_list(word), word)

    def test_a_validate_command_holds_no_other_percent(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            for task in tasks(path):
                _, args = module(task)
                command = args.get("validate") if isinstance(args, dict) else None
                if isinstance(command, str) and stray_percent(command):
                    offenders.append(f"{rel(path)}: {task.get('name')}: {command[:80]}")
        self.assertEqual(offenders, [], "spell it without % or double it (rule 41)")
        scan.check(self)
        for stray in ("sh -c 'ln -s a \"${conf%/*}/b\"' %s", "%d %s", "x %"):
            self.assertTrue(stray_percent(stray), stray)
        for fine in ("visudo -cf %s", "sh -c 'printf %%s x' %s", '"$(dirname -- "$c")" %s'):
            self.assertFalse(stray_percent(fine), fine)

    def test_templates_in_yaml_hold_single_backslashes(self):
        jinja = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.S)
        offenders = []

        def walk(value, where):
            if isinstance(value, dict):
                for item in value.values():
                    walk(item, where)
            elif isinstance(value, list):
                for item in value:
                    walk(item, where)
            elif isinstance(value, str):
                offenders.extend(
                    f"{where}: {m.group(0)[:80]}" for m in jinja.finditer(value) if "\\\\" in m.group(0)
                )

        scan = Scan(minimum=MINIMUM_FILES)
        variables = role_var_files()
        for path in [scan.seen(p) for p in ansible_files()] + variables:
            for doc in yaml.safe_load_all(path.read_text()):
                walk(doc, rel(path))
        scan.check(self)
        self.assertEqual(offenders, [], "write one backslash: YAML keeps it, ansible passes it on as is")

    def test_templates_in_yaml_write_no_escape_outside_a_regex(self):
        offenders = []

        def walk(value, where):
            if isinstance(value, dict):
                for item in value.values():
                    walk(item, where)
            elif isinstance(value, list):
                for item in value:
                    walk(item, where)
            elif isinstance(value, str) and ("{{" in value or "{%" in value) and "\\" in value:
                offenders.extend(f"{where}: {literal}" for literal in literal_escapes(value))

        scan = Scan(minimum=MINIMUM_FILES)
        for path in [scan.seen(p) for p in ansible_files()] + role_var_files():
            for doc in yaml.safe_load_all(path.read_text()):
                walk(doc, rel(path))
        scan.check(self)
        self.assertEqual(
            offenders, [], "write lines with a loop: the escape reaches the text as two characters (rule 13)"
        )
        self.assertEqual(literal_escapes("{{ a | join('\\n') }}"), ["'\\n'"])
        self.assertEqual(literal_escapes("{{ a | regex_replace('\\n$', '') is search('\\t') }}"), [])
        self.assertEqual(literal_escapes('{% raw %}{{ join "\\n" $s }}{% endraw %}'), [])

    def test_a_scratch_rpm_database_is_made_by_the_import(self):
        """rpmdb runs in a domain of its own under SELinux, which may write no database outside
        /var/lib/rpm: Slurm's repository could not be signed on a bare Rocky Linux (2026-12-26).
        rpmkeys --import makes the database it is given."""
        found = [
            rel(path)
            for path in tracked("roles/**/*.yml", "roles/**/*.j2", "roles/**/*.sh", "playbooks/**/*.yml")
            if re.search(r"rpmdb\b[^\n#]*--initdb", re.sub(r"(?m)^\s*#.*$", "", path.read_text()))
        ]
        self.assertEqual(found, [], "import the key with rpmkeys --dbpath instead")

    def test_packages_are_installed_through_repo_package(self):
        scan, direct, gated = Scan(INSTALL_GATED_OK, MINIMUM_FILES), [], []
        for path in map(scan.seen, ansible_files()):
            for task, conditions in conditioned_tasks(path):
                name, args = module(task)
                if task.get("check_mode") is True:  # always a preview: it installs nothing
                    continue
                if name in INSTALLERS and installs(args):
                    direct.append(f"{rel(path)}: {task.get('name')}")
                if name == "repo_package" and installs(args):
                    if HOST_STATE.search(" ".join(map(str, conditions))) and not scan.excuse(rel(path)):
                        gated.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(direct, [], "install through repo_package, which names the packages (rule 35)")
        self.assertEqual(gated, [], "an install is not skipped for what the host has (rule 35)")
        scan.check(self)

    def test_a_read_of_apts_cache_tries_again(self):
        scan, offenders, held = Scan(minimum=MINIMUM_FILES), [], 0
        for path in map(scan.seen, ansible_files()):
            if "/molecule/" in rel(path):
                continue
            for task in tasks(path):
                name, args = module(task)
                if name in ("command", "shell") and APT_READ.search(str(args)):
                    held += "until" in task
                    if "until" not in task and str(task.get("failed_when")).lower() != "false":
                        offenders.append(f"{rel(path)}: {task.get('name')}")
        self.assertEqual(offenders, [], "give it until, retries and delay (rule 51)")
        self.assertGreater(held, 10)
        scan.check(self)
        for reads in ({"argv": ["apt-get", "-s", "-q", "autoremove"]}, "apt-cache pkgnames g++-",
                      {"argv": "{{ ['apt-get', '--simulate'] + x }}"}):  # fmt: skip
            self.assertTrue(APT_READ.search(str(reads)), reads)
        self.assertFalse(APT_READ.search(str({"argv": ["apt-get", "-q", "update"]})))

    def test_an_install_is_told_from_the_rest(self):
        for yes in (
            {"name": "a"},
            {"name": ["a", "b"], "state": "latest"},
            {"deb": "/x.deb"},
            {"pkg": "a,b"},
        ):
            self.assertTrue(installs(yes), yes)
        for no in (
            {"update_cache": True},
            {"name": "a", "state": "absent"},
            {"name": "*", "state": "latest"},
        ):
            self.assertFalse(installs(no), no)
        for gate in (
            "x.rc == 0",
            "y is changed",
            "p not in ansible_facts.packages",
            "quiet_install_missing | length > 0",
        ):
            self.assertTrue(HOST_STATE.search(gate), gate)
        for free in (
            "ansible_facts.os_family == 'Debian'",
            "nfs_tune_network | bool",
            "x_state == 'present'",
        ):
            self.assertFalse(HOST_STATE.search(free), free)

    def test_a_block_condition_is_not_set_inside_it(self):
        offenders = []
        for path in ansible_files():
            for task in tasks(path):
                if "block" not in task or "when" not in task:
                    continue
                inside = set_inside(task)
                hit = sorted(references({"when": task["when"]}) & inside)
                if hit:
                    offenders.append(f"{path.relative_to(ROOT)}: {task.get('name')}: {', '.join(hit)}")
        self.assertEqual(offenders, [], "decide in a task before the block (rule 32)")

    def test_an_included_roles_block_condition_names_its_own_settings(self):
        included, offenders = included_roles(), []
        for path in ansible_files():
            role = rel(path).split("/")[1] if rel(path).startswith("roles/") else None
            if role not in included:
                continue
            for task in tasks(path):
                if "block" in task and "when" in task and includes_role(task):
                    hit = sorted(references({"when": task["when"]}) & dependency_settings(role))
                    offenders += [f"{rel(path)}: {task.get('name')}: {name}" for name in hit]
        self.assertEqual(offenders, [], "give the include its own when (rule 42)")

    def test_an_inherited_condition_is_found(self):
        self.assertIn("component_record", included_roles())
        self.assertIn("deepops_component_record", dependency_settings("component_record"))
        self.assertNotIn("component_record_path", dependency_settings("component_record"))
        block = yaml.safe_load("[{block: [{block: [{ansible.builtin.include_role: {name: x}}]}]}]")[0]
        self.assertTrue(includes_role(block))
        self.assertFalse(includes_role({"block": [{"ansible.builtin.include_tasks": "x.yml"}]}))

    def test_lists_are_joined_in_their_own_order(self):
        scan = Scan(minimum=MINIMUM_FILES)
        paths = [*ansible_files(), *role_var_files(), *tracked("roles/*/templates/**")]
        union = re.compile(r"\|\s*union\b")
        offenders = [
            f"{rel(path)}:{number}"
            for path in map(scan.seen, paths)
            if path.is_file()
            for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1)
            if union.search(line)
        ]
        self.assertEqual(offenders, [], "(a + b) | unique keeps the order (rule 49)")
        self.assertTrue(union.search("{{ a | union(b) }}"))
        scan.check(self)

    def test_a_closed_directory_leaves_deepops_own_open(self):
        """Rule 54."""
        settings = {}
        for path in role_var_files():
            settings.update({k: v for k, v in (load(path) or {}).items() if isinstance(v, str)})
        own = re.compile(r"\{\{ (deepops_(?:dir|state_dir|cache_dir)) \}\}(/.*)?")
        one = re.compile(r"\{\{\s*(\w+)\s*\}\}")

        def below(path):
            """(the directory of deepops' own PATH is in or is, whether it is below it)."""
            for _ in range(5):
                if found := own.fullmatch(path):
                    return found[1], bool(found[2])
                path = one.sub(lambda m: settings.get(m[1], m[0]) if m[1] not in OWN else m[0], path)
            return None, False

        def filled(text, values):
            return re.sub(r"\{\{ (item[.\w]*) \}\}", lambda m: values.get(m[1], m[0]), str(text))

        def made(task):
            """Each directory TASK makes: (path, mode)."""
            name, args = module(task)
            if name != "file" or not isinstance(args, dict) or args.get("state") != "directory":
                return
            items = task.get("loop") if isinstance(task.get("loop"), list) else [None]
            for item in items:
                values = (
                    {f"item.{k}": str(v) for k, v in item.items()}
                    if isinstance(item, dict)
                    else {"item": str(item)}
                )
                yield filled(args.get("path"), values), filled(args.get("mode"), values)

        OWN = ("deepops_dir", "deepops_state_dir", "deepops_cache_dir")
        scan, offenders, closed = Scan(minimum=MINIMUM_FILES), [], 0
        for path in map(scan.seen, ansible_files()):
            open_ = set()
            for task in tasks(path):
                for directory, mode in made(task):
                    parent, is_below = below(directory)
                    if parent and not is_below:
                        open_.add(parent)
                    elif parent and re.fullmatch(r"0?[0-7]?[0-7]{2}[0-6]", mode) and int(mode[-1]) & 5 != 5:
                        closed += 1
                        if parent not in open_:
                            offenders.append(
                                f"{rel(path)}: {task.get('name')} ({directory}, {mode}) before {parent}"
                            )
        self.assertEqual(offenders, [], "make the parent first (rule 54)")
        self.assertGreaterEqual(closed, 5)
        scan.check(self)

    def test_no_key_is_a_boolean_word(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(
            scan.seen, [*ansible_files(), *role_var_files(), *tracked("config.example/**/*.yml")]
        ):
            offenders += [f"{rel(path)}: {key}" for key in boolean_keys(load(path))]
        self.assertEqual(offenders, [], "name it otherwise, or quote it (rule 43)")
        self.assertEqual(boolean_keys(yaml.safe_load("a: [{on: 1, b: {no: 2}, 'off': 3}]")), [True, False])
        scan.check(self)

    def test_a_unit_lookup_fails_on_an_error(self):
        acting = ("state", "enabled", "masked", "daemon_reload")
        offenders = []
        for path in ansible_files():
            for task in tasks(path):
                name, args = module(task)
                if (
                    name == "systemd_unit"
                    and isinstance(args, dict)
                    and not any(k in args for k in acting)
                    and str(task.get("failed_when", "")).lower() == "false"
                ):
                    offenders.append(f"{path.relative_to(ROOT)}: {task.get('name')}")
        self.assertEqual(offenders, [], "a missing unit is not-found, no failure: drop failed_when (rule 34)")

    def test_systemd_is_reloaded_where_that_is_due(self):
        scan, offenders, kept = Scan(minimum=MINIMUM_FILES), [], set()
        for path in map(scan.seen, ansible_files()):
            if rel(path).startswith("roles/nvidia-dgx/"):  # DGX hosts alone, which no test here has
                continue
            for task in tasks(path):
                name, args = module(task)
                if name in ("systemd_unit", "systemd_service", "systemd") and isinstance(args, dict):
                    bare = args.get("daemon_reload", "due") not in ("due", False)
                else:
                    bare = name in COMMANDS and "daemon-reload" in str(args)
                key = (rel(path), task.get("name"))
                if bare and key in RELOAD_OK:
                    kept.add(key)
                elif bare:
                    offenders.append(f"{key[0]}: {key[1]}")
        self.assertEqual(offenders, [], "daemon_reload: due (rule 52), or RELOAD_OK with why nobody can know")
        self.assertEqual(kept, set(RELOAD_OK), "an exception no task needs any more")
        scan.check(self)

    def test_no_skipped_task_takes_a_registered_name(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, ansible_files()):
            data = load(path)
            for items in task_lists(data if isinstance(data, list) else []):
                offenders += [f"{rel(path)}: {name}" for name in overwritten(items)]
        self.assertEqual(offenders, [], "give the second result a name of its own (rule 53)")
        scan.check(self)

    def test_a_result_a_skipped_task_overwrites_is_found(self):
        first, second = {"command": "a", "register": "x"}, {"command": "b", "register": "x"}
        self.assertEqual(overwritten([first, {**second, "name": "b", "when": "y"}]), ["b"])
        self.assertEqual(overwritten([{**first, "when": "y"}, second]), [], "it runs whenever the first does")
        blocks = [{"block": [first], "when": "y"}, {"block": [second], "when": "not y"}]
        self.assertEqual([overwritten(items) for items in task_lists(blocks)], [[]] * 3, "each on its own")

    def test_a_unit_that_writes_its_output_to_a_file_runs_one_command(self):
        scan, offenders = Scan(minimum=MINIMUM_FILES), []
        for path in map(scan.seen, tracked("roles/**", "playbooks/**", "config.example/**")):
            if path.is_file() and not rel(path).startswith("roles/galaxy/"):
                offenders += [f"{rel(path)}: {o}" for o in reopened_output(path.read_text(errors="replace"))]
        self.assertEqual(offenders, [], "let the program write the file itself (rule 37)")
        scan.check(self)

    def test_an_output_file_opened_again_is_found(self):
        unit = "[Service]\nStandardOutput=truncate:/run/x/.y.new\nExecStart=/bin/y -\n"
        self.assertEqual(reopened_output(unit), [])
        for more in ("ExecStartPost=+/bin/mv a b\n", "ExecStartPre=/bin/z\n", "ExecStart=/bin/z\n"):
            self.assertEqual(reopened_output(unit + more), ["StandardOutput=truncate:/run/x/.y.new"], more)
            self.assertEqual(reopened_output((unit + more).replace("truncate:", "append:")), [], more)
        self.assertEqual(len(reopened_output("[Service]\nStandardError = file:/x\n")), 1, "a drop-in")
        inline = "      a: |\n        [Service]\n        ExecStart=/a\n      b: |\n        [Service]\n"
        one = "        StandardOutput=file:/x\n        ExecStart=/b\n        [Install]\n"
        self.assertEqual(reopened_output(inline + one), [], "each unit on its own")
        self.assertEqual(len(reopened_output(inline + "        ExecStop=/c\n" + one)), 1)

    def test_a_block_condition_set_inside_it_is_found(self):
        block = yaml.safe_load("""
        - when: [x | length == 0, done is not defined]
          block:
            - ansible.builtin.set_fact: {x: found}
            - ansible.builtin.command: {argv: [true]}
              register: done
              vars: {y: 1}
        """)[0]
        self.assertEqual(sorted(references({"when": block["when"]}) & set_inside(block)), ["done", "x"])


def role_includes(task):
    """The role a task includes or imports, or None."""
    name, args = module(task)
    return args.get("name") if name in ("include_role", "import_role") and isinstance(args, dict) else None


def includes_role(block):
    """Whether a role is included in BLOCK, at any depth."""
    inner = [t for key in ("block", "rescue", "always") for t in block.get(key) or []]
    return any(includes_role(t) if "block" in t else role_includes(t) for t in inner)


@functools.cache
def included_roles():
    """Every role some task includes: in a play that does not list it, its dependencies'
    settings are seen by its own tasks alone."""
    return {role_includes(t) for path in ansible_files() for t in tasks(path)} - {None}


@functools.cache
def own_settings(role):
    files = [p for p in role_var_files() if rel(p).startswith(f"roles/{role}/")]
    return frozenset().union(*(load(p) or {} for p in files))


@functools.cache
def dependencies(role):
    """ROLE's dependencies, theirs included."""
    meta = ROOT / "roles" / role / "meta" / "main.yml"
    found = set()
    for item in (load(meta) or {}).get("dependencies") or [] if meta.is_file() else []:
        name = item if isinstance(item, str) else item.get("role") or item.get("name")
        found |= {name} | dependencies(name)
    return frozenset(found)


def dependency_settings(role):
    """The settings ROLE reads from its dependencies, not its own."""
    return frozenset().union(*map(own_settings, dependencies(role))) - own_settings(role)


def boolean_keys(node):
    """NODE's keys, at any depth, that YAML read as true, false or null."""
    if isinstance(node, dict):
        return [k for k in node if k is None or isinstance(k, bool)] + boolean_keys(list(node.values()))
    return [k for item in node for k in boolean_keys(item)] if isinstance(node, list) else []


def reopened_output(text):
    """The output files of TEXT's [Service] sections (a unit, or units inline in YAML) that
    more than one command line opens, or a drop-in whose command lines are elsewhere."""
    found = []
    for section in re.split(r"(?m)^\s*(?=\[\w+\]\s*$)", text):
        if section.startswith("[Service]"):
            commands = re.findall(r"(?m)^\s*Exec\w+\s*=", section)
            outputs = re.findall(r"(?m)^\s*(Standard(?:Output|Error)\s*=\s*(?:truncate|file):.*)$", section)
            found += outputs if len(commands) != 1 else []
    return found


# A command that reads apt's cache alone, as a text, a list or a template of one.
APT_READ = re.compile(r"\bapt-cache\b|\bapt-get[\s',\"]+(?:-s|--simulate)\b|_host_baseline_simulation")


def set_inside(task):
    """The names a set_fact or register inside TASK's block, rescue and always sets (a
    task's own vars stay its own)."""
    found = set()
    for key in NESTED:
        for inner in task.get(key) or []:
            if not isinstance(inner, dict):
                continue
            if module(inner)[0] == "set_fact":
                found |= {k for k in module(inner)[1] if k not in ("cacheable",)}
            if isinstance(inner.get("register"), str):
                found.add(inner["register"])
            found |= set_inside(inner)
    return found


def task_lists(items):
    """ITEMS and every list of tasks inside it: a play's, a block's, its rescue's and always'."""
    yield items
    for item in items:
        for key in (*PLAY_LISTS, *NESTED):
            if isinstance(item, dict) and item.get(key):
                yield from task_lists(item[key])


def overwritten(items):
    """The tasks of the list ITEMS that register, on a condition, what one before them did."""
    seen, found = set(), []
    for task in items:
        name = task.get("register") if isinstance(task, dict) else None
        if name in seen and "when" in task:
            found.append(task.get("name"))
        seen |= {name} - {None}
    return found


if __name__ == "__main__":
    unittest.main()
