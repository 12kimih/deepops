# Component state: off means removed

`tests/component-state/` enforces these rules for every component in the registry.

## The rule

The configuration is the desired state of every host. A deploy makes each host match
it, whatever was there before:

- A component whose switch is on is **present** on the hosts of its target group.
- A component whose switch is off, and any component on a host outside its target
  group, is **absent**: what deepops installed for it is removed.
- A converged rerun changes nothing (`changed=0`), in both states.
- A version change leaves only the new version: the old one's files, packages and
  units go in the same run.
- **Data is never removed** by a switch or a group change: databases, registry image
  stores, Prometheus and Grafana data, NFS export contents, homes, backups, caches a
  user filled. Only software, configuration, units and containers go. Turning a switch
  back on finds the data where it was.

## Interface (every component role)

```yaml
# roles/<role>/defaults/main.yml
<role>_state: present        # present or absent
```

- `tasks/main.yml` asserts the value (present, absent, or kept: do nothing), then
  includes `present.yml` or `absent.yml`.
- `absent.yml` undoes exactly what `present.yml` does, through the shared modules:
  packages through `host_baseline` (`tasks_from: absent`), files in shared directories
  through `recorded_files`, Helm charts through `helm_release` (`state: absent`),
  accounts never (an account owns files on shared storage).
- `absent.yml` acts only on what deepops recorded installing (next section), so it
  never purges a package the OS shipped (rsyslog, chrony, apache2) and costs one fact
  read on a host that never had the component.
- Variables that meant started/stopped (`prometheus_state`, `nvidia_dcgm_state` in the
  exporter role and others) are renamed `_service_state`, and their paired `_enabled`
  knobs `_service_enabled`, retired with pointers, so `_state` and `_enabled` never
  read like the component switch. The test reads `_state` in role defaults only
  (`helm_release.state` is an argument, not a setting).

## The component record

`roles/component_record` keeps `/etc/ansible/facts.d/deepops_components.fact` on each
host. It is the host's own, like `deploy_record`, so it stays right after a limited run
or a run from another operator's machine.

- **Items have owner sets.** For every package, unit, path, container and fstab entry
  (`mount:<mountpoint>`), the record
  holds the set of components that need it, not a per-component list. A component
  going absent leaves every set; only items whose set became empty are removed
  (packages through `host_baseline`). nginx for the web gateway, python3-kubernetes for the chart
  roles, dkms and headers for the driver and MOFED, Docker for everything that runs
  containers: no special cases, and nothing another component needs is purged. An
  orphaned fstab entry is removed from fstab, never unmounted: the live mount stays
  until the next boot (unmounting under logged-in users fails or hangs).
- **Only well-formed items.** A path item (`file:`, `dir:`, `edit:`, `mount:`) is an
  absolute, normalised path below `/`, a name item its kind's name, and a `file:` item
  is no directory on the host. A call given any other item fails before anything is
  worked out or removed: a task result's text in a component's items once left its
  real file out of the record, and the file went as an orphan. Such an item the record
  already holds leaves it with its last owner and is never acted on; the run says so.
  A file goes by unlink, a directory (`dir:`) only when empty. A directory a component
  owns with everything in it is a `tree:` item (the CUDA toolkits, the HPC SDK, a venv's
  store), the one kind removed whole: only by the host whose record holds the component,
  never a package's directory, one with a mount in it or one the record still names.
  `tests/component-state/test_item_kinds.py` renders every role's items and compares
  each with what the tasks make there.
- **Edits and claims.** A package's or the system's file a role edits in place
  (`edit:<path>`: `/etc/login.defs`, `/etc/pam.d/sshd`, a line in `/etc/idmapd.conf`) is an
  item like any other, but never removed: an owner letting go of it leaves the file. A
  role that is no component, and each instance of a shared writer (an apt repository,
  `package_repo:<name>`; a cluster command, `cluster_command:<path>`), records what it
  writes with a claim (`tasks_from: claim`, its whole set each run, nothing removed).
  The hand-change report (roles/host_drift) and stale_files read every `file:`, `edit:`
  and `dir:` item as deepops' own (`plugins/module_utils/host_audit.py` record_claims),
  so what deepops wrote is never mistaken for a hand change.
- **Intent first.** `present.yml` records its component as `installing` with the items
  it will add before it changes anything, and `present` with its version after; a run
  that fails midway leaves items absent can still find.
- **Adoption.** Every role has a cheap detect step (dpkg-query of its packages, its
  units and paths). On its first run with the framework, present or absent, what it
  finds is adopted into the record, as `build_record` adopts existing builds. Hosts
  deployed before the record existed, and leftovers installed by hand, are cleaned up
  like anything recorded. Without a record, absent takes only what shows deepops made
  it: a name or text that says deepops or names the role (`# Managed by roles/<role>`;
  `plugins/module_utils/deepops_marks.py`: a bare `Ansible managed` is any Ansible's,
  a site's too, so it never counts for a removal), or, for a file an
  earlier version wrote unmarked, its whole content matching that version's shape
  (`<role>_legacy` in the role's vars/main.yml, passed as `component_record_legacy`:
  regexes anchored on deepops' own text, so a site's file of the same name or one
  edited by hand never matches).
- **Versions.** A changed version removes the items only the old version owned.
- **absent** starts from the record and the detect step: nothing found, nothing to do
  (`end_role`). After removal the component's entry goes.
- **Check mode.** absent previews (host_baseline already lists what apt would purge)
  and nothing writes the record under `--check`.
- **Recorded once finished.** The digests are recorded by the last play that still installs,
  applies or proves something: where `cluster-bot.yml`'s last play proves that the bot
  reaches its hosts, that play records it, so a bot that reached nobody stays behind,
  whoever ran the playbook. `tests/component-state/test_sources.py` refuses a play after the
  record unless it records too, or stops every host before one that does, or says there why
  its failure is not unseen.
- **Seen by Prometheus.** roles/os_updates publishes each record
  (`os_updates_component_info`, `os_updates_package_component_info`,
  `os_updates_component_source_info`) as soon as a deploy writes it: the play's end runs
  what exports the record (`deepops_component_record_readers`, roles/os_updates_defaults,
  in the task that writes it), and the daily measurement does too.
  A reader its role runs on the host but that is not installed yet (a deploy before
  os-updates.yml, or a reader newer than the host's last os-updates.yml) makes the run
  warn with the playbook to run: until then what was recorded stays unseen, and
  ComponentNotDeployed would name hosts that are deployed. And
  `scripts/deepops/component_playbooks.py` generates each component's playbook as a
  series (`roles/prometheus/files/rules/components.yml`): a component at two versions
  across its hosts (a run limited to some of them) or a local package at two versions
  alerts with each host's version and the playbook that brings them level.
- **Looked for, or not ported.** What a host should have if it has the hardware (the GPU
  and BMC exporters, `state="if-hardware"`) is never deployed until its playbook looked
  there, which records either way. What a host's platform has no role for yet
  (`deepops_platforms` pending, [Platforms](platforms.md)) is nothing to deploy:
  `deploy.py` says it in a line and leaves it out, no alert names it
  (`deepops:component_unported:info`), and once the role is ported it is never deployed as
  any other.
- **Behind the repository.** Hosts can agree and still be behind: a pin bumped, the
  checkout synced, the playbook not run. `scripts/deepops/component_expected.py` reads
  each role's own `component_record_version` expression and resolves it per host from
  the role defaults and the site config (the settings.py model). The result is the
  expected component state, a node_exporter textfile on the Prometheus host
  (`component_expected_dir`, the site's resolved state on its own host, never in the
  repository): every prometheus.yml run writes it, and so does `scripts/deepops/sync.py`
  after each move of the checkouts, so it follows the checkouts without a playbook run.
  Its directory is root's and writable by the administrators' group
  (`deepops_admin_group`), the group that holds the shared checkout and the deploy locks,
  so the file follows whichever administrator moved the checkouts or deployed last.
  Whoever can write it can silence or spoof the alerts that read it, which an
  administrator, with sudo, can anyway; nobody else may.
  `ComponentVersionNotPinned` is one alert a component (class `backlog`), naming the
  hosts whose recorded version is another in the command that installs it. A component whose version only the host can work out
  (a fact, a value set at run time) is named in the head of that file, unchecked, with
  the reason.
- **Fixed but never deployed.** The same version can still run older code: a role fix
  that only limited runs reached since leaves the other hosts on the old one, and their
  deploy record looks current. Each whole deploy records on the host a source digest
  (`scripts/deepops/component_source.py`) for every managed role its plays applied, a
  component or not (next section): its role's files; of the roles it pulls in, what of
  them runs from any of its own tasks files (most pick theirs by state at run time, so
  each counts; the tasks files reached, their handlers, templates, files and modules) and
  the defaults that code reads, of the component map only the entries it names; the
  playbook that applies it; the in-tree plugins and repository files those name; the
  version of each Ansible collection they name (`roles/requirements.yml`); the
  config values of the settings its code reads (another role's too, one only the config
  sets, and through hostvars every host's), of the settings those values or the defaults
  read in turn (a gateway's upstream, grafana_upstream, names grafana_port), in a mapping
  or a list too, and every config file they name under inventory_dir (one the config's
  git ignores, a licensed package, by its size); and the inventory's groups it reads
  (`groups`, `machines`, `group_names`, the play's hosts), so a host added to a group
  puts behind what lists that group's hosts (slurm.conf, /etc/hosts, cluster.json) and
  nothing else. A read is what a template evaluates, a condition, or a string a
  controller script reads a setting by: a task's name, a comment, a program's prose, a
  part of a quoted path or a plain string in a default never is (a list of role names in
  one put every component behind at each roster change). A component that reads only the
  holders of a role (`people | people_with_role('admin')`) counts their entries alone,
  one that reads them all counts none (who is in the roster is the digest of the role
  `roster`, whose playbook, `roster.yml`, applies it everywhere it is read), and what only checks before a change (`CHECKS`) counts for none. A vars file vaulted whole hides its names from all this;
  `config_lint.py vaulted` refuses one (vault each value inline).
  Files count by what they say to whoever reads them (`scripts/deepops/source_meaning.py`),
  never by their text where a parser takes them: a comment, a blank line, a task's name, a task
  that only checks, a page of documentation change nothing. YAML counts as parsed, in its
  order; a template as Jinja parses it, every character it writes; a module and the
  controller's Python by their syntax tree; a file of filters by the functions that are named,
  with what they call. What is put on a host as a file counts by its text, its comments too, and
  so does what no parser takes. A component's state (`deepops_components`) counts by what it
  comes to on the host, for the components that are asked of it: worked out from the whole map
  and every group, it put a hundred components behind for a rule of one (2026-12-28). A
  working tree with uncommitted changes counts as it is, a config file in YAML (the
  roster) as parsed. `land.py` says what of a change puts ten components or more behind on
  every host (`component_source.py wide`): often a narrower one does. component_record itself is left out of every
  closure and has its own digest (`record_source`). So is a shared role's whole run (kind
  `shared`, next section, the cluster_tools package): a fix to the package is one
  playbook for the package, not one for every tool that pulls it in, while the parts a
  tool includes with `tasks_from` (its config, its command) and the settings it reads that
  come with the shared role stay that tool's. `ComponentNotDeployed` names each
  playbook, after a day, that has hosts whose recorded digest is not what the
  checkouts give now, with those hosts in its command and the components beside it (one
  alert a playbook: a change across the roles is a line a playbook, not one a host and
  component); a host with no digest yet is not compared. `ComponentNeverDeployed` names
  the playbook for those instead: the expected state carries the state the deploy gives each component
  on each host (`deepops_component_expected_state_info`, the registry's own
  `components_desired` over the switches as the config resolves them; a managed role no
  switch decides is present on each host a play of its playbook names, where the whole
  deploy of the host's kind imports it, as the boot target or the locale), and a component
  wanted present with no digest there, on a host that reports its record, warns after
  a day with the playbook. A host that answers but exports no record at all
  (`roles/os_updates`, which exports it, never deployed there:
  `deepops:component_record_unreported:info`) has nothing to compare, so everything wanted
  present there counts as never deployed (2026-12-02: master's rsyslog config dated from June,
  imjournal holding 27G of deleted journals, and nothing said so). A component the site
  holds back on a host (`deepops_deploy_holds`, `deepops_component_held_info`) never warns
  there, while another cluster of the inventory that does not hold it is behind as ever, and a
  part of it that is not held (`slurm_jobs`, below) warns as any does. A shared plugin is code of
  every component that uses it, so a change there flags them all at once (one
  notification, grouped by alert): the whole deploy brings them level.
  `scripts/deepops/deploy.py` brings every host level in one command (and runs again what
  its last run did not end well, [Ansible](ansible.md#a-run-that-did-not-end-well)): it reads what is
  behind here, orders the playbooks as the site's deploy does and runs each by itself on
  the hosts that lack it, so a failure stops no other (`--list`, `-l`, `--only`, `--skip`;
  one given with no name in it is refused, never read as everything).
  With `--check` each run is a preview (`--check --diff`) and changes nothing, so after the
  first they run eight at a time, each one's output shown whole in the same order. `--only X`
  brings `cluster-tools.yml` first where that package is behind on X's hosts: the other
  playbooks refuse to run on another package than the checkout's.
  It says what the site holds back, with the reason and what of it is not held, every time, and the hosts that export
  no record; with any such host the playbook that starts the records runs first.
  `scripts/deepops/sync.py` prints which hosts' expected versions and sources a move
  changed and the playbooks to run; `component_expected.py changes --from REV` says the
  same for any revision.

## One desired-state map

A component registry (one data file, `roles/deploy_defaults/vars/main.yml`)
lists each component once: its role, the switch of each deploy that turns it on, its
target group in each deploy, and the components it `needs`. One filter computes, per
host and once per run, the map component -> present or absent from every switch and
group of both deploys, so a host in the Slurm and the Kubernetes deploy keeps what
either wants. A component another present component `needs` is present (Docker, the
container toolkit: no switch of their own, gone when nothing needs them; their data,
`/var/lib/docker` and `/var/lib/containerd`, stays).

The switch decides the state, never whether the play runs. Plays run on every host of
the deploy and read their state from the map:

```yaml
# playbooks/slurm-cluster.yml
- name: Install rsyslog server
  import_playbook: generic/rsyslog-server.yml

# playbooks/generic/rsyslog-server.yml: every host of the deploy converges
- hosts: "{{ hostlist | default('slurm-cluster') }}"
  roles:
    - role: deploy_defaults
    - role: rsyslog_server
      rsyslog_server_state: "{{ deepops_components.rsyslog_server }}"
```

A component that names the hardware it serves (`hardware: gpus` on the DCGM exporter,
`hardware: bmc` on the IPMI exporter, `hardware: infiniband` on rdma-core) is present
only on a host whose own facts
(`roles/facts`, kept between runs for `-l`) show that hardware. The host's play and
Prometheus's scrape targets (`component_hosts` over the facts `roles/peer_read` reads from
each host) go by the same facts, so
an exporter is scraped exactly where it runs. `component_expected.py`, which reads no
facts, says `if-hardware` of it, and the host is behind until a whole deploy looked there:
that notes in the record (`looked`) the digest it had, the hardware the host lacks and the
fact it read. While the fact reads the same, `deploy.py` and the alerts leave the host be;
one that gets the hardware later, or whose component changed, is behind again.
A component whose role records "nothing to install" for want of hardware
(`component_record` tasks_from `nothing`) names it as `idle_without`: the same note, and no
version is asked of the packages an image brought to a node without the hardware. A component with `not_with` is absent where
a component it names is present: the log client never runs on the log server
(`not_with: [rsyslog_server]`), which would forward its own lines to itself.

A component the site manages itself (`managed: false` in its entry, such as Docker with
`docker_install: false` on DGX OS) is `unmanaged`: every phase passes `kept` to its role.
A component whose role is not yet ported to the host's platform (`roles/platforms`) is
`kept` where it would be `absent`: the role never ran there, so it has nothing to remove
([Platforms](platforms.md)). A playbook that needs a component on its own hosts whatever
the map says imports it, or applies its role, with `deepops_phase: require`
(`ngc-ready-server.yml`'s Docker, and the Slurm build host's in `slurm.yml`).

Every entry, and every managed role below the registry, also says whether users use it:
`user:` names the steps of `scripts/validation/validate_user_paths.py` that prove it as an
ordinary user, or is `false`. A deploy runs as root, so only those steps show that what
users are told to do works. `scripts/validation/user_paths_coverage.py check` (part of
`scripts/check.sh`) fails when an entry does not say, names a step the suite lacks, or a
step proves no entry.

### A component another playbook depends on

A playbook never moves a shared component it only depends on. The cluster_tools package,
Docker and the NVIDIA Container Toolkit are changed by their own playbooks
(`slurm-cluster/cluster-tools.yml`, `container/docker.yml`,
`container/nvidia-container-toolkit.yml`) and by a site deploy. Elsewhere:

- Docker and the toolkit are installed where their program is missing and otherwise left
  as they are (`docker_only_if_missing`, `nvidia_container_toolkit_only_if_missing` on the
  import).
- The cluster_tools package is published where there is none. A live one is kept while the
  modules the play's programs use hold the same code as the checkout
  (`scripts/deepops/tool_modules.py`); where one differs, the host stops before anything
  is written, and the message names the `cluster-tools.yml` run to make first. A component
  being removed needs nothing of it.

A program that imports the package without being one of its modules (the Slack bot) is in
the same release: one switch moves both. Before the switch its code and config are tried
from the release with the interpreter the host has; after it, each service that imports
the package is restarted and watched, and one that does not stay up puts the release
before it back and fails the play. `generic/cluster-bot.yml` installs the bot's unit,
libraries and config, not its program.

A play records none of them as deployed when it left them.

## What a deploy records

Every role a play applies whole that changes a host has an entry: a component in
`deepops_component_registry`, every other one in `deepops_managed_roles` beside it (same
file), with its kind and the one playbook that brings its hosts level:

| kind | what it is | examples |
|---|---|---|
| component | present or absent, the interface above | chrony, prometheus, cluster_tools |
| policy | a value the role keeps (an enum, a mode); another value instead of absent | os_updates, node_user_policy, ai_agent_rules, nvidia_ecc, maintenance_window (its window, or none) |
| oneshot | a migration or a setting made once | deepops_hosts, move-home-dirs, site_secrets |
| permanent | converged on every run, no removal path yet | slurm (with MUNGE), sshd, people, host_baseline, mofed |
| shared | a role many roles pull in whole (a meta dependency), whose run is the same on a host whichever of them runs it: its own digest, left out of theirs | cluster_tools_lib |
| operation | a step run on request; registered, never recorded | maintenance, nvidia-dgx-firmware, preflight |

Only components enter the present/absent map: the other kinds are never removed by a
switch. Whole means the play's `roles:` or an include_role/import_role in its tasks
without `tasks_from`; a role used only in part (`tasks_from`) is a library of the role
that uses it, and so are roles named `*_defaults` or `*_paths` and roles of only checks
and facts.

The record is one step, the last post_task of every play that applies an entry
(`component_record` `tasks_from: sources`, with `component_record_sources_also` naming
the roles the play's tasks include whole). It flushes the handlers first, so it runs
after the play's roles, tasks and handlers, and records for each host still in the play
the digest of every entry the play applied. The play's own `roles:` count
(`plugins/action/play_sources.py`), never `ansible_play_role_names`: ansible-core adds
every role a task includes to that, one included in part too. A host that failed a task or a handler, or
was unreachable, left the play and records nothing; `--limit` records the hosts it ran;
`--tags`, `--skip-tags` and `--check` record nothing, keeping what was recorded before. A
component's digest is written only while its record says present (an absent one is
never brought back); the other kinds' go beside the components (`managed`). A shared
role's digest is recorded by every play whose roles pull it in whole
(a play's own roles name no dependency), so any tool's play records the
package it installed. `sync.py` and `component_expected.py changes` name for it as few of
those playbooks as reach every host one of them does, its own entry's first. No role
records its own digest. `tests/component-state/test_sources.py` fails a play that
applies an entry without the step as its last post_task, a whole role a play applies
that has no entry, and an entry whose playbook does not apply it.

An entry's playbook is an expression over the settings where the site decides it, as
the playbooks' own gates do: people is applied by `people.yml` without a directory and by
`authentication.yml` with one (`people.yml` refuses there), so sync.py and the expected
state name, for each host, the playbook that runs on it. A site holds a component or a
role back from a deploy with `deepops_deploy_holds` ({name: reason}): sync.py names it
apart, with the reason, and never among the playbooks to run. The whole deploy
(`playbooks/slurm-cluster.yml`) leaves a held `slurm` alone too, so a node image built
meanwhile keeps the Slurm its cluster runs.

A part of a role that a hold of the role need not stop has an entry of its own that names
the role (`part_of`), so its own digest: a play that applies the role whole records both, and
a playbook of its own brings the part alone. `slurm_jobs` is Slurm's (the job scripts, node
access, the submit policy: `roles/slurm/tasks/jobs.yml`). Its playbook is `slurm.yml`, and
`slurm-jobs.yml` where the site holds `slurm` back, which the whole deploy then runs in
`slurm.yml`'s place, in a node image too. Slurm's own digest stays behind until the hold is
lifted, and `deploy.py` says both: what is held, and what of it is not. Holding `slurm_jobs`
as well stops that too ([Holding Slurm back](../slurm-cluster/slurm-upgrade.md#holding-slurm-back)).

A role's coverage starts with its first whole run: until then it has no digest and
ComponentNotDeployed does not compare it; a component (not the other kinds) wanted
present there is ComponentNeverDeployed's. Slurm and MUNGE are `permanent`, not
components: no deploy removes them ([Uninstalling Slurm](../slurm-cluster/slurm-uninstall.md)
is done by hand). A run of slurm.yml limited by `--tags`
(the prolog and epilog) records nothing, so a fix there stays unlisted until slurm.yml
runs whole.

## The packages a role installs

What a host is meant to have is what its roles install. apt marks a package installed
by name as manual and never removes it by itself, whoever asked: a role, or a person
years ago (a login node kept a source build's `-dev` packages for a year). To tell the
two apart the record holds, beside the components, the packages each role's installs
named (`named`: {role: [package, ...]}).

No role lists them: every install goes through `repo_package`, which notes the names it
was given (no version, no architecture; a `.deb` file's own name) under the roles that
asked. Those are the task's role and the roles that include it or depend on it, of
which the outermost and the ones the play applies itself count: a helper such as
`python_venv` installs for its caller. A play's own task counts under its file. The
play's last step (`tasks_from: sources`, above) writes the note to the record:

- in a run that ran all of it, each role the play applied whole names exactly what it
  named in this run, so a package a role no longer installs leaves the record;
- under `--tags` or `--skip-tags` the names are only added; `--check` writes nothing;
- a host that left the play records nothing, and a component that goes absent takes
  its names along.

So an install task is never skipped for what the host already has (rule 35: the
modules install only what is missing, and a skipped task names nothing). A delegated
install names nothing (the note is the play host's), and a play that applies no entry,
so has no record step (the bootstrap playbooks, some Kubernetes helpers), records none.

`host_baseline` reads `named` when it looks for hand installs
(`host_baseline_manual_packages_keep`): a package a role names is claimed, like one a
component records (`package:` items, which also decide what a component's removal
takes) and one the site declares (`software_extra_packages`). A role's names are there
from its first whole deploy on; until every play of a host has run once, the report's
"claimed by nothing and left alone" still holds what the roles installed before, which
is why a site first lets go only of names it lists (`host_baseline_manual_packages_only`).
The same claims decide what `host_baseline_unsourced_packages_keep` purges: an installed
package no repository supplies (a release's leftovers, a vendor's or a beta's `.deb` or
`.rpm`) that nothing claims, on the Debian family from `apt-cache policy`, on the RHEL
family from `dnf repoquery` (`--extras`, `--upgrades`); a host with no record yet is left
alone. A package that goes never takes a file a component that stays claims (a `file:`
or `edit:` item; `record_kept_files`), as nvidia-docker2 shipped `/etc/docker/daemon.json`,
which `roles/docker` writes: rpm moves such a file aside and host_baseline puts it back,
even when a package's script failed the removal midway; dpkg's purge would delete it, so
that purge is held.

## Order

Each component play passes its state through `component_phase(deepops_phase)`. Run alone
it converges (`converge`). A deploy imports it twice: with `install` in the install
order, where an absent component waits (`kept`), and with `remove` in a final phase,
where only absent components act. Installs follow the registry's `needs` graph (a
topological order) and removals its reverse, which the test checks: pyxis before enroot before the container toolkit;
exporters, then their dashboards, then Alertmanager, then Prometheus and Grafana; usage
report and metrics before cluster_tools_lib; HPC SDK registration before Lmod; NFS
clients before the server.
- Reboot-class and access-class components never go implicitly: the NVIDIA driver,
  Docker, authentication (NIS, the directory), fail2ban (its removal lifts every
  ban), the Storage Scale client, and the NFS server (unexporting /home hangs every
  client, as on 2026-11-18), among others. Their registry entry
  says `removal: explicit`; where no rule holds the map gives `kept` and the role does
  nothing. The site retires one by naming it in `deepops_component_removals`: it goes
  from every host no rule wants it on and stays where one does. Naming a component
  without `removal: explicit` stops the deploy.
- Retiring a component is a code fact, not a site choice: its registry entry says
  `retired: "<why, since when>"`, has no rules or needs, and nothing needs it. It is
  absent on every host whatever `removal` says (a site-managed one stays unmanaged), so
  its role's absent path runs everywhere, adopting what deployments before component
  records left; a deploy imports its play in the removal phase only. Once every site
  has converged, one commit deletes the entry, the role and the play, with
  `retired_settings` entries for any of its settings a site may still set, and names the
  component in `stale_files_components` (`roles/stale_files`): a host whose record still
  holds it (away since then, restored from an old image) is rid of what the record says
  was installed for it, at its next `host-baseline.yml` or `leftovers.yml`.

## What absent must undo besides packages

- Files a component drops into another's directory: an exporter's file_sd endpoint
  file on the Prometheus host (left behind, ExporterDown fires forever); the
  dashboards it provisions through `grafana` `tasks_from: dashboards`; every textfile
  writer's `.prom` file in the node exporter's directory and its persistent copy. These
  go through `recorded_files`, so the owner of the directory keeps the rest.
- Data and configuration never share a directory: Grafana's provisioned dashboards
  move from `/var/lib/grafana` (its database: data) to `/etc/grafana/dashboards`
  (configuration), once, in its role.
- Validators treat a component that is absent by design as absent, not as a broken
  rollout.

## Not components

Each of these that a play applies as a role has a `deepops_managed_roles` entry of its
kind (What a deploy records), so a fix to it is tracked like a component's.

- Migrations and one-shot settings have no absent state: move-home-dirs, hostname and
  /etc/hosts, swapoff, bootstrap-python, Kubespray itself.
- **Policies** are enums, not present/absent: os_updates (security, off, unmanaged:
  off disables unattended upgrades, it does not purge the package), node_user_policy,
  ai_agent_rules (`ai_agent_rules_state: absent` removes the files it installed). `disable-cloud-init` is one-way: off
  (`deepops_disable_cloud_init: false`) leaves cloud-init as it is, disabled where an
  earlier run disabled it. The test keeps
  them on an explicit list and checks each value has its own converging path.

## Enforcement (tests/component-state)

- Every role in the registry has `<role>_state` in its defaults, an `absent.yml`, a
  detect step, and calls `component_record` in both paths.
- Every role a play applies whole that changes a host has an entry, and every play that
  applies one ends with the record (test_sources.py).
- Every deploy switch is in the registry; no import is skipped on `when: <switch>`,
  and the playbooks' order agrees with the `needs` graph. A switch a deploy still
  gates an import on is listed in the test's `GATES` with why: a policy, a one-shot
  setting. The list only shrinks: a name
  no gate uses fails the test.
- No `absent.yml` removes a path listed as data in its role's defaults
  (`<role>_data_paths`), or any directory recursively unless the record names it.
- A molecule scenario per component group runs present, rerun (`changed=0`), absent, rerun
  (`changed=0`), present again (data still there).
