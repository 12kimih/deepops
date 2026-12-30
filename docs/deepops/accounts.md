# Accounts: the people roster, NIS or LDAP

Users and their access come from one roster, `people.yml` next to the inventory
(`config.example/people.yml`). A deploy turns it into accounts in one directory, which
every node reads:

| | NIS | LDAP |
|---|---|---|
| Server | `roles/nis_server` on the `[nis-master]` host; Ubuntu alone, server and clients: the RHEL family has no NIS from its release 9 on | `roles/ldap_server` (OpenLDAP on Ubuntu, 389 Directory Server on Rocky Linux) on the `[ldap-server]` host, or on several ([More than one server](#more-than-one-server)) |
| Accounts | the server's local files, made by `roles/people` | entries made from the roster on every run |
| Client | `roles/nis_client` (ypbind) | `roles/sssd_client` (SSSD) |
| Passwords | the server's `/etc/shadow` | the directory (`passwd` on any node changes it) |
| On the wire | NIS, unencrypted; maps any host in `securenets` can read | StartTLS with the cluster's own CA; nothing to anonymous binds |
| Server down | no lookups | nodes answer from SSSD's cache; cached users log in |

Settings (AUTH in `config.example/group_vars/all.yml`):

- `directory_service`: what each host reads accounts from: `nis`, `ldap` or `none`.
  It defaults to `nis` when `nis_domain` and `nis_server` are set. It can differ per
  host while a cluster moves from one directory to the other.
- `nis_domain` and `nis_server` turn NIS on. `ldap_suffix` (`dc=example,dc=internal`)
  turns LDAP on.
- `directory_groups` and `directory_netgroups`: the cluster groups (the Docker socket
  group) and netgroups (administrator sudo) every directory publishes. Members come from
  the roster: by a role, or by a key of each person's own (`where: {lab: a}`, but those in
  `except`), so a lab's group holds whoever the roster puts in the lab, from their first
  deploy to the day they leave. Each collaboration folder of `shared_projects` adds its group to them
  (`directory_groups_all`, [shared-space.md](../slurm-cluster/shared-space.md)).
- The roster's `reserved_logins`: names no person may have, such as the shared space's
  directory under `/home`; the roster check refuses them.
- `ldap_readers`: the read-only accounts that search the directory. `sssd` is the
  nodes', `grafana` finds who signs in there. Their passwords are files under
  `ldap_secrets_dir` (`files/ldap/<reader>.password`). The first play of
  `authentication.yml` makes them when missing (`roles/site_secrets`, vaulted), so
  nobody types or chooses them. If a file is lost, a new one is made, and the directory
  and the clients take the new password on the next run.

## Everyday account tasks

Each routine change is one command of `scripts/deepops/people.py` with `--apply`, run in the
clone deploys run from:

```bash
uv run scripts/deepops/people.py add <login> --set lab=<lab> --name "<name>" --apply
```

It does the whole task ([roster_apply.py](../../scripts/deepops/roster_apply.py)):

1. edits the roster on the newest state of the config's origin, commits and pushes it
   (the clone itself is never edited, and an edit someone else pushed meanwhile is kept);
2. moves the clone's config to it (`sync.py --config-only`: an account brings no newer
   deepops onto the hosts), waiting for a deploy that is under way;
3. deploys what the edit puts behind (`deploy.py --only roster`, and for a role each
   component that reads it), the packages it needs first;
4. asks every host for the account, its directories and its Slurm associations
   (`playbooks/utilities/people-check.yml`);
5. makes a new person's first password and shows it once (`directory-password --first`), or
   with `--key '<their .pub line>'` puts their SSH public key into their home
   (`playbooks/utilities/people-key.yml`) and makes none.

A step that fails stops it, says why and leaves what was done. `people.py apply <login>`
finishes it: every step may run again, and a password someone has is never replaced.

Without `--apply` the command edits the roster file alone (`config/people.yml`, or
`--file`) and prints the commands that apply it: for a change to review first, or one
committed with others. Each edit keeps the file's comments and order, writes nothing
unless the result passes `people.py check` (the deploy's own rules), and changes nothing
when the person already is as asked.

| Task | Command (with `--apply`) | Then |
|---|---|---|
| What a person holds | `people.py show <login>` | |
| Everyone, or who holds something | `people.py list [--role R] [--account A] [--qos Q] [--status S]` | |
| A new person | `people.py add <login> [--set lab=L] [--account A] [--name N] [--slack ID] [--hosts H,...]` | hand over the password it shows |
| A last day | `people.py leave <login> --on YYYY-MM-DD` (`--cancel` takes it back) | |
| Leaving now | `people.py leave <login>` | |
| Nothing left of them | `people.py purge <login>` | `people-purge.yml`, as it prints (`-e people_purge_only=<login>`: theirs alone, whoever else is due) |
| Slurm accounts | `people.py account <login> --add A --remove B --default C` | |
| A role (`admin`, `docker`, `deployer`, `break_glass`, ...) | `people.py role <login> --grant R` or `--revoke R` | |
| A QoS beyond their account's (a PI's priority QoS) | `people.py qos <login> --grant Q [--account A]` or `--revoke Q` | |
| A temporary disk quota exception | `people.py quota-exception grant <login> --path /home --factor 1.5 --days 30 --reason TEXT`; `revoke`, `list` | |
| Finish one that stopped | `people.py apply <login>` (no `--apply`) | |
| Check anyone, or everyone | `ansible-playbook -K playbooks/utilities/people-check.yml [-e people_check_logins=<login>]` | |

By hand, `uv run scripts/deepops/deploy.py` runs each playbook a host is behind
on, and records it. Who is in the roster is one component, `roster`, whose playbook
`playbooks/roster.yml` runs under the people tag the per-person tasks of every role that
reads the roster, minutes where the whole playbooks took most of an hour. A role whose
per-person tasks are a small part of it keeps them in task files `tasks/people.yml` includes
(`roles/slurm`), run on the hosts that have a share by a playbook of their own
(`playbooks/slurm-cluster/slurm-people.yml`). Who holds a role
is part of what each reader of the role records (sshd's last-resort accounts, the
administrators' exemptions), so a grant or a revocation adds the playbooks of those
alone. On a cluster with nothing else behind, an edit is those playbooks and nothing more.

- **A directory beside the home** on another shared filesystem is made with the account where
  `people_data_dirs` names it (`{"/data": "0750"}`: `/data/<login>`), and goes with the
  person's files at a purge.
- **A QoS beyond the account's** is the person's own association's QoS list: the
  account's QoS with that one added, by priority (`accounts: {gpu: {qos: [low, high, pi]}}`,
  with `pi` the PI's QoS, declared in the accounting file). Without `--account` it goes in the
  account the roster already grants it in. `--revoke` takes it back, and a list that is
  the account's again is no longer written.
- **Accounts** that `member_accounts` gives every member are everyone's: adding one
  changes nothing, removing one is refused. A person's other accounts are theirs, one for a
  person without a role of `several_accounts`, and those of projects (`project_accounts`)
  beside it; the
  deploy removes an association the roster no longer gives
  ([accounting.md](../slurm-cluster/accounting.md#what-the-deploy-removes)).
- **A role** another one requires (`docker` requires `admin`) is granted by name, never
  implied: the check names the missing one.
- **A quota exception** is `disk_quota_exceptions` in the person's entry: under each
  filesystem its factor, first and last day and reason
  (`/home: {factor: 1.5, from: 2026-12-15, until: 2027-01-14, reason: ...}`); the roster
  check holds the limits on how large, how long and how many at once. `list` shows the
  days each has left.

A person's way out has three steps:

1. **Last day** (`leave --on`): from the next day no jobs and no role; login lasts
   `people_leave_grace_days` (14) more days, to take the files away.
2. **Left** (`leave` without a day, or past the grace): `status: left`, the account
   locked, nothing held. The files stay `people_leave_keep_days` after the last day.
3. **Purged** (`purge`, only once the login has stopped): nothing of the person stays on
   the cluster. The entry keeps their `uid` (and `gid`) and the day they left alone,
   so neither number is ever given to someone else. The next deploy
   removes the local account and its own group (where the roster's accounts are local),
   the directory entry and its group, and the Slurm user with every association
   (`slurm_accounting_revoke`). `playbooks/utilities/people-purge.yml`, named the logins
   it lists as due, removes their directories (`people_purge_paths`: on the host where each is
   local, or from `people_purge_parallel_host` on a parallel filesystem such as GPFS), and on every host
   ends their processes and removes their mail spool, their crontab and their lingering
   flag.

### Requests approved in Slack

Where the site sets `cluster_account_requests` (`roles/deploy_defaults`), the cluster bot
keeps the account requests an administrator approved, and one command on the provisioning
machine applies them:

    uv run scripts/deepops/people.py requests            # what waits
    uv run scripts/deepops/people.py requests --apply    # apply each you say yes to

The bot holds no credential of the config or of a host, and what it says is checked before
anything runs: the form is the one that was approved (its digest), the approver holds the
`admin` role in the roster and is not the person it is about, and an administrator's account
is never removed this way. Each request then runs the commands of the table above (`add`,
`leave`, `purge`), and its roster commit names it (`Account-Request:`), which is what the
limits below count from.

- A new account gets the SSH key of the request, and no password.
- A removal locks the account at once. The files go once `hold_days` have passed since that
  commit, at the next `--apply`; until then an administrator may stop it in Slack: the files
  stay and the account stays locked.
- No more than `per_day` are applied within a day.

A step that fails is told in Slack by its name alone; what it printed is in the file the
command names on the provisioning machine. Finish an account there with `people.py apply
LOGIN`, and a removal with `people.py purge LOGIN --apply` and `people-purge.yml`.

## Login names

A cluster that moves onto deepops keeps its people's logins. Renaming an account would
break its home, the owner of its files, its SSH keys, its Slurm history and the habits of
the person who uses it. So the roster takes every name that `useradd` creates on the
supported platforms, and refuses only a name that breaks something here. The rule is in
one place, `plugins/filter/logins.py`. The roster check, the local accounts, the cluster
bot's join form and the tools that take a login (`shared_data`, `move_to_owners`, the
Slurm snapshot) all import it. Each refusal states its reason.

| A login may | Because |
|---|---|
| hold letters of either case, digits, `.`, `_` and `-` | POSIX composes a portable user name from the portable filename character set (POSIX.1-2024 3.409, 3.265). `useradd` takes `[a-zA-Z0-9_.][a-zA-Z0-9_.-]*` on Rocky Linux 9 (shadow-utils 4.9 with Red Hat's goodname patch), Rocky Linux 10 and Ubuntu 26.04 (4.15 and later, upstream). On Ubuntu 24.04 (4.13 with Debian's relaxed-names patch) it takes more. |
| start with a digit or `_` (`1ab`, `_svc`) | `useradd` takes both on every supported platform. |

| A login may not | Because |
|---|---|
| hold any other character, including the trailing `$` that `useradd` allows | Outside POSIX's set, `useradd` refuses it. A trailing `$` marks a Samba machine account, not a person. |
| start with `-` | POSIX. Every command would read it as an option. |
| start with `.` | The home directory would be hidden (systemd's [user name rules](https://systemd.io/USER_NAMES/) call this problematic). Tools that keep a file per login, such as `ssh_rate`, treat a dot file as one of their own. |
| be all digits (`1234`) | `useradd` and systemd refuse it, because it would be read as a UID. |
| be a number to a program that tries a number first: digits joined by `_` (`1_000`), `0x1f`, `0b101` | Ansible's user and file modules call Python's `int()` on an owner or a group before they look the name up (`module_utils/basic.py`, `user.py`). `setquota` reads a name with `strtoul(name, 0)` (quota-tools `user2uid`). Either way the account or the limit would land on another UID. |
| be longer than 32 characters | utmp keeps 32 (`UT_NAMESIZE`, what `who` and `last` record). `useradd` on Rocky Linux 9 refuses a longer name, and so does `adduser` on Ubuntu. |
| equal another login except for case (`Ab` and `ab`) | Slurm's accounting compares user names without case (sacctmgr(1), `user`), and so does the directory's `uid` (RFC 4519 2.39, `caseIgnoreMatch`). The two people would be one person there. The same goes for a reserved name and for the group of a collaboration folder. |

Upper case works in Slurm only with `PreserveCaseUser` in slurmdbd.conf's `Parameters`,
which `slurm_dbd_conf_defaults` sets. Without it slurmdbd stores `Ab` as `ab`, a name that
no login has, so the association gets no UID and every job from that person is refused.
If a site's own `slurm_dbd_conf` `Parameters` leaves it out, the accounting tasks refuse
any login with an upper case letter. A cluster that ran without it holds such a user in
lower case: `slurm_snapshot.py` reports it, the deploy adds the association under the
login's real case, and the lowered one is left unmanaged for you to revoke.

YAML reads some bare names as something other than text. In YAML 1.1, which Ansible
uses, `no`, `on`, `yes` and `true` are booleans. A date (`2024-01-01`) is a date in both
YAML versions, and `1e3` is a number in YAML 1.2, which the roster editor uses. Quote
such a login in the roster (`'no':`, `owners: ['on']`). The roster check names any key
that YAML did not read as text. `people.py add` and the bot quote these logins
themselves.

Every directory is a component (`docs/deepops/component-state.md`) with
`removal: explicit`. A switch or a group never takes one away, because that would lock
its users out. A site retires one by naming it in `deepops_component_removals`.

## A person's own group

Each person has a group of their own, named like the login. Its GID is the person's
`gid` in the roster, or their UID when they set none (`people_gid` in
`plugins/filter/people.py`). Every consumer reads the GID there: the local accounts,
the directory's person and group entries, and the owners of the homes, the scratch
directories and the container stores. Nothing derives a group from the UID.

A cluster set up by deepops needs no `gid`: `people.py add` and the bot give a new
person a UID that is free both as a UID and as a GID, and the group takes that number.
A site that moves onto deepops keeps its numbers. There a person's group is often not
their UID, and one person's UID is often another person's group (groups numbered one
above their users, say). A deploy that wrote GID = UID there would hand each person's
files to someone else's group. So the roster says each group exactly, and the check
(`people.py check`, `people_check`) holds every `gid`:

- to an integer from `people_uid_min` to `people_uid_max` (`roles/people_defaults`);
- to one person's group: no two people share one, and a `gid` may be another person's
  UID only while that person's own group has a GID of its own;
- off every project's `gid` and `read_gid`, off the service accounts' and their groups'
  IDs (`roles/system_accounts`), and off the cluster groups' (`directory_groups`;
  `people_reserved_ids` holds both).

A new person's UID, and a new project's GIDs, avoid all of these and every UID
(`taken_ids`).

A directory does not tell upper from lower case in a name, and Linux does. A shared group
`LAB` beside the person `lab` works in `/etc/group` and is one entry in LDAP, so the
deploy refuses names that differ only in case. To rename a shared group the directory
already has, rename its entry first (`ldapmodify`, `changetype: modrdn`), then
`directory_groups`: its GID, and so the files it owns, stay the same.

A deploy never renumbers an account or a group. `roles/local_accounts` stops when a
local account or its group has another number than the roster's. The LDAP server does
the same: before it changes anything, `ldap_tree` compares each person's `uidNumber` and
`gidNumber`, and their group's `gidNumber`, with what the directory holds, and refuses
the whole run, naming each entry. Either way, make the roster say what the host or the
directory has, or move the host onto the roster's numbers.

Hosts whose accounts were made by hand, one by one, give the same person another UID on
each: the roster can hold one number only. `playbooks/utilities/people-renumber.yml`
moves each host's local accounts onto it, in a maintenance window:

```sh
ansible-playbook -K playbooks/utilities/people-renumber.yml -e hostlist=<hosts> --check
ansible-playbook -K playbooks/utilities/people-renumber.yml -e hostlist=<hosts>
```

Each roster person's UID, their own group's GID and their subordinate ID ranges
(`people_subid_base`, `people_subid_count`) become the roster's. So does every file on the
host's local filesystems that has an old number, its POSIX ACL entries included, in one
walk that reads each file's owner before moving it: a number one person leaves and another
takes moves once. The preview names what moves, and refuses a number another account,
group or range holds. While it walks, nobody logs in (`/run/nologin`) and the people's
processes are ended, all but the session that runs it, which ends after. On a Slurm
controller slurmdbd and slurmctld restart then: they keep the numbers they first read, and
would refuse the person's jobs. Then the people component finds every account as the
roster has it. An apply cut short mid-walk leaves its record
(`/var/lib/deepops/people-renumber/state.json`) and the next apply refuses to start: walking
again would move some files twice.

`sacct -u <person>` shows only the jobs they ran since: slurmdbd keeps with each job the
number it ran under, and no command changes it (sacctmgr(1) lists what `modify job` can).
`sacct -a` shows the earlier ones too, under their name.

To draft a migrating site's roster from its live accounts, save `getent passwd` and
`getent group` from the host that holds them, then:

```sh
uv run scripts/deepops/people.py import --passwd passwd.txt --group group.txt \
    --groups groups-draft.yml > people-draft.yml
```

Each account from `people_uid_min` to `people_uid_max` (`--uid-min`, `--uid-max`)
becomes a person with its UID, its own group's `gid` where that is not the UID, its
shell where it is not `people_default_shell`, and its comment as `name`. The groups those
people share (a lab's group, numbered in the person range and no one's own) go to
`--groups` as `directory_groups`, each with its GID and members, for the site's
group_vars. The import reads no password field and writes no hash. The draft ends with
what neither can say, one comment line each:

- a primary group several people share, or one not named like the login (that person
  gets no `gid`, so the check names any clash it makes);
- a group named like the login that is not their primary group;
- the OS's own groups (below `people_uid_min`, such as `wheel`): give what they grant
  through the roster's roles;
- a shared group on someone's own group's GID, and members that are not drafted people;
- a home that is not `<people_home_root>/<login>`. The roster has no home of its own:
  move the home there, or set `people_home_root`.

It also lists any problem `people.py check` finds in the draft. Review it, add the roles,
accounts and attributes, then check it. `slurm_snapshot.py config --group` drafts its
people the same way.

## The LDAP directory

The tree is RFC 2307: what NIS served, one to one, so the move keeps every UID and GID
(`plugins/filter/directory.py`).

| Branch | Entries |
|---|---|
| `ou=people` | `uid=<login>`: the roster UID, their own group's GID ([`people_gid`](#a-persons-own-group)), home, shell. Someone who has left keeps the entry, so the UID stays reserved. The entry is expired (`shadowExpire: 1`, `pwdEndTime` 1970-01-02), with a nologin shell and no password, so SSSD refuses every login, SSH keys included, and the server refuses every bind. |
| `ou=groups` | each person's own group (`cn=<login>`, the same GID) and `directory_groups_all` (`directory_groups` and the collaboration folders' groups), members as `memberUid` |
| `ou=netgroups` | `directory_netgroups` as `nisNetgroupTriple` `(,user,)` |
| `ou=services` | the read-only accounts, under the `services` password policy |
| `ou=policies` | the password policies (`slapo-ppolicy(5)`): `people`, the default, from `ldap_server_password_policy`; `services`, the read-only accounts', with none of its checks |

Each run makes the tree match the roster (`roles/ldap_server/library/ldap_tree.py`).
Under groups, netgroups, services and policies, anything the roster does not declare is removed.
An empty roster, group list, netgroup list or reader list would remove every entry of its kind:
the run stops before any change instead, unless `directory_groups_allow_empty` or
`directory_netgroups_allow_empty` says the empty list is meant (the roster and the readers never are).
A person is removed only once purged (`status: purged`). An account the roster does not
list stops the run, so the roster gains it as `status: left`. A person's `uidNumber` or `gidNumber`, or their
group's, is never changed: the run stops before any change instead
([A person's own group](#a-persons-own-group)).
Someone leaving has `ends:` (their last day) and keeps logging in for
`people_leave_grace_days` (14) more days: the entry's `shadowExpire` and the local
account's expiry are that day, both from `people_login_ends` (one derivation,
`people_login_expires` in plugins/filter/people.py), so login stops then without a deploy.
The entry's `pwdEndTime` is 00:00 UTC of the same day: from then the server itself
refuses the person's binds (the password policy overlay), so every client stops them,
Grafana's login (which checks no expiry) included, as `sssd-ldap(5)` recommends
("the LDAP server should deny the bind request"). An SSH login with a password then
fails at the password step ("Permission denied", counted by fail2ban like a wrong
password) rather than at the account check ("account has expired"); a key login still
meets the account check.
Slurm stops earlier, the day after `ends`, also without a deploy: with
`slurm_enable_submit_holds`, `roles/submit_holds` holds everyone past their end, and
`sbatch`, `srun` and `salloc` refuse their new jobs with the dates (running jobs go on).
The next deploy then deletes their Slurm associations (`slurm_accounting_revoke`, from
`people_former`: left, or past `ends`), whatever `slurm_accounting_prune` says. Their
container image stores age out unused (`container_storage_gc`). Their files stay for
`people_leave_keep_days` (60, `cluster_user_stale_days`) after `ends`; removing them is an administrator's step
(`playbooks/utilities/people-purge.yml`), which the alert `PeopleFilesDue` asks for
(`PeopleFilesDueSoon` says it once, a week ahead):
each deploy publishes when every such directory falls due, on the host where it is
(`people_purge_due_timestamp_seconds`), so the day passing needs no deploy.
Setting someone back to `status: active`, or dropping `ends:`, gives the account back: the
entry loses its expiry and nologin shell (a new password is set, since leaving removed
it), and a local account loses the lock `roles/people` put on it (expiry day 1, the `!`
before the hash).

Access rules:

- A password is readable by nobody. A bind checks it, and its owner may change it. The
  old passwords a policy keeps (`pwdHistory`) are readable by nobody.
- Everything else is readable by whoever bound: SSSD, Grafana, a person.
- Anonymous binds see nothing.
- `olcSecurity: ssf=71` refuses any operation that is not over TLS or the local socket.

Root manages the server over the local socket (`ldapi:///`, SASL EXTERNAL).

The CA (`roles/internal_ca`) lives on the first server and lasts `internal_ca_days`. It signs the
server's certificate for `ldap_server_names` and renews it `internal_ca_renew_days` before it expires.
Every client trusts the CA at `ldap_ca_file`. The CA is never bought and never renewed
by hand. A renewal happens in a deploy, so the server's certificate and the CA publish
their expiry (`ldap_tls_cert_not_after_seconds`, `ldap_ca_tls_cert_not_after_seconds`,
`roles/tls_expiry`), and the deadline alerts start 30 days ahead: deploy
`playbooks/generic/authentication.yml` then, which renews it and restarts slapd. An
expired certificate takes every SSSD client offline (`ldap_tls_reqcert = demand`).

### More than one server

With hosts in `[ldap-server]` that the `[failover]` group lists too, each of them holds
the whole directory and takes every change, and reads the others' (OpenLDAP's
multi-provider replication; 389 Directory Server runs as one). A host that is a server
asks itself first, any other the failover order, so logins and `passwd` go on with any of
them away, and one that comes back catches up by itself. The deploy fills the tree on one
server; a server that joins, or is built anew, copies it from those that hold it. Deploy
every server together the first time (`-l <all of them>`): one alone that holds no tree is
refused, since the tree it made would be a second one.

`ldap_server_password_host` names the server whose `/etc/shadow` is the source while
`ldap_server_password_source` is `shadow`, when that is not the first.

Each server compares itself with the others every five minutes (`ldap-replication.timer`),
and `LdapReplicationBehind` says which two differ. By hand, on a server:
`ldapsearch -Q -LLL -Y EXTERNAL -H ldapi:/// -s base -b <suffix> contextCSN` prints the same
lines on each.

### Password policy

The overlay is always on; with `ldap_server_password_policy` empty (the default) it
checks nothing but `pwdEndTime`. Its settings are `pwdPolicy` attributes
(`slapo-ppolicy(5)`); the documented ones that matter here:

| Setting | What a person sees |
|---|---|
| `pwdLockout: true`, `pwdMaxFailure: N`, `pwdFailureCountInterval: S` | After N failed binds in a row (within S seconds) every login with the password fails, the right one too, with the same "Permission denied" or "Invalid credentials" as a wrong one: the server tells no one the account is locked (`ppolicy_use_lockout` off). SSH keys still work: a key login binds as no one, and SSSD's account check reads no lock (`ldap_access_order = expire`; `tests/sssd-client/test_key_login_ignores_lock.py` refuses a value that would). |
| `pwdLockoutDuration: S` | The lock lifts by itself after S seconds; 0 keeps it until an operator lifts it. |
| `pwdCheckQuality: 2`, `pwdMinLength: N` | A new password shorter than N bytes is refused, by `passwd` and by `ldappasswd` alike ("Password fails quality checking policy"); a value a user sends already hashed is refused too, since its length cannot be checked. |

`tests/directory/test_password_policy.py` applies the role to a throwaway slapd and checks each row.

The read-only accounts are under `services`, which never locks: failed binds against
`sssd`'s name cannot take every host's lookups offline. Root over `ldapi:///` is a
password administrator: it may set any password, and the shadow mirror's hashes pass.
The overlay itself checks length only. `ldap_server_refused_passwords` (a file, one
password per line) adds slapd-contrib's check module (`slapm-ppm(5)`) with cracklib: a
new password that is on the list, or a variant cracklib makes of one (case, a character
or two added at either end, reversed), is refused ("Constraint violation", "is too weak"),
and so is one with fewer than 5 different characters or a run of neighbouring ones
(`abcdefgh`); it needs `pwdCheckQuality` 1 or 2. The operator is never checked. An
operator lifts a lock on the server:

```sh
sudo ldapmodify -Y EXTERNAL -H ldapi:/// <<'EOF'
dn: uid=<login>,ou=people,<suffix>
changetype: modify
delete: pwdAccountLockedTime
EOF
```

A daily timer dumps the configuration and the tree into `/var/backups/slapd` (root only:
the tree holds password hashes). That copy dies with the server's disk, and with it
every password (the roster rebuilds everything else). `ldap_server_backup_destinations`
keeps sets elsewhere the way the Slurm controller's backups are kept
(`slurm_backup_destinations`, the same code: `cluster_tools.ldap_backup`): a dated
directory of both dumps and their checksums each day, under `<path>/ldap/daily/` and
`<path>/ldap/weekly/` (the Slurm backups' under `<path>/slurm/`, so a destination may
take both; sets from before the folders move in at the next run), an NFS export with
root_squash written as its `owner`, a monthly restore test that loads the newest set
into a scratch directory with `slapadd`, and the same metrics as the Slurm backups' under the prefix
`ldap_backup_` (last run, success, size and status per destination; the restore test's),
and the same alerts (`LdapBackupFailed`, `LdapBackupStale`, `LdapBackupRestoreTestFailed`,
`LdapBackupRestoreTestStale`).
A destination holds every password hash: choose one only administrators can read.

### On Rocky Linux: 389 Directory Server

Rocky Linux ships no OpenLDAP server; there the role runs 389 Directory Server, the
RHEL family's (`389-ds-base`), as one instance, `deepops` (`dirsrv@deepops`), made once
with `dscreate` from `/etc/dirsrv/deepops-dscreate.inf`. Its Directory Manager password
is random and kept nowhere: root manages it over its socket
(`ldapi://%2Frun%2Fslapd-deepops.socket`, SASL EXTERNAL, `dsconf deepops ...`). The
tree, the readers, TLS (StartTLS on 389, and 636 from the first byte), the access rules
and `ldap_server_password_policy` mean the same, with these differences:

- The password policy is 389's (`passwordPolicy` entries under `ou=policies`, each
  person's `pwdPolicySubentry`). A `pwdPolicy` setting 389 has no equivalent for
  (`pwdMaxLength`, `pwdSafeModify`, `pwdGraceExpiry`, `pwdMaxIdle`, `pwdMinDelay`,
  `pwdMaxDelay`, `pwdMaxRecordedFailure`) stops the run. Its syntax check, which
  `pwdCheckQuality` 1 or 2 turns on, also refuses a password holding the person's own
  `uid` or `cn` (a part of 3 characters or more), and `ldap_server_refused_passwords`
  is its own dictionary check (`/etc/dirsrv/refused-passwords`).
- A locked account's bind is answered "Exceed password retry limit": 389 cannot hide the
  lock. An operator lifts it:

  ```sh
  sudo ldapmodify -Y EXTERNAL -H ldapi://%2Frun%2Fslapd-deepops.socket <<'EOF'
  dn: uid=<login>,ou=people,<suffix>
  changetype: modify
  replace: passwordRetryCount
  passwordRetryCount: 0
  -
  delete: accountUnlockTime
  EOF
  ```

- 389 has no `pwdEndTime`: someone past their end day, and everyone who has left, gets
  `nsAccountLock: true` ("Account inactivated"), set by the first deploy on or after the
  day, not at midnight.
- The daily dumps are `dirsrv-config-*.ldif.gz` (the instance's `dse.ldif`) and
  `dirsrv-data-*.ldif.gz` (`dsconf deepops backend export`); an off-host set holds
  `dirsrv-config.ldif.gz` and `dirsrv-data.ldif.gz`. The monthly restore test reads the
  set back (the top entry, someone under `ou=people`, the suffix in the configuration)
  but loads it nowhere: 389 imports only into an instance.

### People who log in to some hosts only

A person's `hosts` in the roster (`hosts: [srv5]`, inventory names) are the only hosts they
log in to, by password or SSH key: a guest or an intern among hosts that share one roster.
The directory carries them in the person's `host` attribute, and each host's SSSD refuses
whoever has the attribute without that host in it (`ldap_access_filter`). The account and its
UID stay the same on every host, so files keep their owner. On the Slurm clusters of the other
hosts they hold no association (`people_accounting` and `people_former` with the cluster's
hosts), so `sbatch -M` does not lead there either. A local copy of the account answers before
the directory: `roles/people` ends its login on a host that is not theirs where it runs;
elsewhere retire the copy first ([Moving to LDAP](#moving-to-ldap)).

Without a directory (`directory_service: none`, `playbooks/generic/people.yml`) each host
has their account, so files name their owner, but on a host not in the list it is expired:
PAM refuses the login, by password or key. A name no host of the inventory has is refused.
NIS serves one list of accounts to every host and cannot keep anyone to some of them:
`authentication.yml` refuses such a roster with it. A last-resort account (role
`break_glass`) has no `hosts`: it is every host's.

### The clients on Rocky Linux

authselect writes the PAM stacks and `nsswitch.conf` there, from the profile a host
selects. deepops' PAM changes are its custom profile `custom/deepops`, composed from
one of the distribution's (`roles/pam_profile`). `roles/sssd_client` makes that base
authselect's `sssd` profile, which a directory client selects, once SSSD is online:
`passwd` and `group` read the files, then SSSD; the features the host had stay on
(`with-mkhomedir` included), and a line deepops took out of the old base stays out of
the new one (`pam_localuser`'s account line on a node with `pam_slurm_adopt`). Removing
the client gives the profile for local users back (`local`, or `minimal` on Rocky Linux
9). On Rocky Linux 10 sssd runs as the user `sssd`, so its configuration is
`root:sssd 0640`, as the package ships it.

The read-only account's password is not in `sssd.conf` but in a snippet beside it
(`directory_sssd_reader_file`, `/etc/sssd/conf.d/`, the same owner and mode), so a node
image holds no secret: `roles/warewulf` moves the snippet to the nodes' runtime overlay
([warewulf.md](../slurm-cluster/warewulf.md)).

## Moving to LDAP

A cluster whose people are NIS accounts, or local accounts in one host's files (the
head node's `/etc/passwd` and `/etc/shadow`, copied to the other hosts), moves them into
the directory with each person's UID, GID, home, shell and password hash. The *account
source* is the host whose files hold them: the NIS master, or that head node. Nobody is
locked out at any step: the directory is filled before any host reads it, a host reads
it before its local copies go, and its local copies go only where the directory answers
for each name with the same number. Each step has a way back. Run each command from
`~/deepops`. Preview with `--check` first.

0. **The roster says what the accounts are.** Draft it from the account source
   ([A person's own group](#a-persons-own-group), `people.py import`), and check that
   every person's UID, own group's GID, shell and home (`<people_home_root>/<login>`)
   are the ones the source has: the directory serves the roster's.

1. **Stand up the directory on the account source.** In `group_vars/all.yml`, set
   `ldap_suffix`. In the inventory, add the account source to `[ldap-server]`. Have one
   host make the people's homes, the account source or another that may write `/home` as
   root: `people_manage_accounts: true` there (no client makes a home at login;
   `scripts/deepops/config_lint.py homes` finds it missing). In
   `group_vars/ldap-server.yml`, set `ldap_server_password_source: shadow`, so every
   run, and every `passwd` on that host at once (`directory-shadow-mirror.path`), copies
   each person's hash from its `/etc/shadow` into the directory as
   `{CRYPT}<hash>` and users keep their passwords (a SHA-512 crypt hash, `$6$`, binds
   on slapd and on 389 Directory Server alike; a locked one, `!` or `*`, gives no
   password). Another LDAP server on that host (one installed by hand) must be gone
   first, since it holds the ports: keep its configuration and data
   (`slapcat -n 0`, `slapcat -n 1`) where only root reads them, and stop and remove it.
   Its own entries are not carried over: the directory holds the roster alone, so a
   person it held is in the roster already, and anything else stays in the copy.

   ```sh
   uv run ansible-playbook -K playbooks/generic/authentication.yml -l <source>
   ```

   On the account source, check that a person's own password binds:

   ```sh
   LDAPTLS_CACERT=/etc/ldap/deepops-ca.crt ldapwhoami -x -ZZ -H ldap://<source> -D uid=<login>,ou=people,<suffix> -W
   ```

   Back: clear `ldap_suffix`; no host reads the directory yet.

2. **Canary.** Choose one drained node and set `directory_service: ldap` in its
   `host_vars`. Then run:

   ```sh
   uv run ansible-playbook -K playbooks/generic/authentication.yml -l <node>,<source>
   ```

   SSSD answers after the host's own files (`passwd: files sss`), so the node's local
   copies still answer first and nothing changes for anyone yet. On the node, check:

   - `sssctl domain-status cluster` reports Online.
   - `getent -s sss passwd <login>` gives the same line as `getent -s files passwd <login>`.
   - `id <admin>` lists the Docker group.
   - `getent netgroup <admin netgroup>` answers.
   - `sudo -v` works as an administrator.
   - An SSH password login works.
   - A job (`srun id`) shows the same groups.

   Back: delete the host_vars line; the node's local files answer as before (and the
   NIS client takes its `nis` source back).

3. **The rest.** Set `directory_service: ldap` in `group_vars/all.yml`, run the same
   playbook for every host, and check as in step 2. Warewulf nodes read the directory
   from their image: build it again (`playbooks/provisioning/warewulf-image.yml`) and
   boot them on it. The image then keeps no account of its own in the people range
   ([warewulf.md](../slurm-cluster/warewulf.md), Accounts), so the nodes have the
   server's local copies (while it has them) and the directory's.

4. **Passwords to the directory.** Retire the account source's local copies of the
   roster accounts: they shadow the directory, and `passwd` there would change the
   local password. Any other host that holds copies
   (one the old setup copied them to) is retired the same way; Warewulf nodes follow the
   server by themselves, since a change of its account files builds their overlays
   again (`warewulf_syncuser_rebuild`).

   ```sh
   uv run ansible-playbook -K playbooks/utilities/retire-local-accounts.yml -l <source> --check
   uv run ansible-playbook -K playbooks/utilities/retire-local-accounts.yml -l <source>
   ```

   A retired person's hash is the directory's from then on: `ldap_server_password_source:
   shadow` copies only the hashes the source still holds. An administrator whose local
   account stays on the account source (the path in when the directory is down,
   `cluster_sudoers_local_people`) changes it with `passwd` there (`pam_unix` comes first
   and ends the password stack on success, before `pam_sss`): while the source stays
   `shadow`, it is copied to the directory at once. With
   `ldap_server_password_source: ldap` the directory owns every password, and such an
   administrator has two: change the directory's with
   `LDAPTLS_CACERT=/etc/ldap/deepops-ca.crt ldappasswd -x -ZZ -H ldap://<source> -D uid=<login>,ou=people,<suffix> -W -A -S`.

   The playbook keeps a copy of `passwd`, `group`, `shadow` and `gshadow` under
   `/var/backups/deepops-local-accounts/<time>/`. It removes an entry only where the
   directory answers with the same number. It keeps the way in while the directory is
   down: the last-resort accounts (`people.yml` role `break_glass`) of a site that sets
   `break_glass_password`, once their login is proven on the host
   (`playbooks/generic/break-glass.yml` first), so that every administrator has one
   password, the directory's; without them, the members of the local administrators' group
   (`deepops_admin_group`: `sudo`, `wheel` on the RHEL family). The groups the directory
   does not serve stay too. `userdel` takes each
   person out of every local group, so the playbook puts back every membership the
   directory does not have (a lab's or a project's group) and keeps that group local,
   except of the groups in `retire_local_groups_given_up`. To serve such a group from the
   directory, declare it in `directory_groups` (`people.py import --groups` drafts it).
   `userdel` also drops a user's subordinate ID ranges (`/etc/subuid`,
   `/etc/subgid`), which the directory does not serve; the playbook copies them first
   and puts them back. People stay logged in through it: the directory names the owner of
   their processes from then on.

   Back: copy the four files of the newest set back to `/etc` (each is the whole file:
   check with `diff` that nothing else changed since); with
   `ldap_server_password_source: shadow` the next run copies their hashes to the
   directory again. A password changed in the directory since is not in the copy.

5. **Retire NIS** (a NIS cluster). Set `nis_domain: ""` and `nis_server: ""`, and add
   `nis_client` and `nis_server` to `deepops_component_removals`. Then run
   `playbooks/slurm-cluster.yml`; its removal phase takes the clients off first, then
   the master.

## Logging in between hosts

With `sshd_hostbased_group` (roles/sshd, e.g. `slurm-cluster`) a user logged in on one
member reaches the others as themselves by host-based authentication, with no key of
their own; a Slurm node's PAM still admits only users with a job there, and root is
never admitted this way. Each member proves itself with its host key: the role reads
every member's current keys and its addresses inside `cluster_networks` (each of them:
a second network such as IPoIB too), resolves each address's names on the host it
writes (`/etc/hosts`: `<host>-ib0`), and writes from that one list
`/etc/ssh/ssh_known_hosts`, `/etc/ssh/shosts.equiv` and the client setting
(`/etc/ssh/ssh_config.d/20-hostbased.conf`, signing through `ssh-keysign`), so a member
reached by any of its names or addresses is admitted the same way. On
Rocky Linux 9 `ssh-keysign` reads the host keys as group `ssh_keys` (0640), on 10 and on
Ubuntu as root (0600), as each distribution's packages make them; Warewulf's nodes get
theirs as their image needs them from roles/warewulf (Warewulf 4 serves every node the same keys from
`/etc/warewulf/keys`, so they stay across reboots). It also retires the old login scripts
that made every user an unprotected key pair and authorized it
(`stale_files_login_key_scripts`: a hand-written `ssh-key.sh` and `.csh`, and Warewulf's
`ssh_setup.sh` and `.csh`, which roles/warewulf also deletes from its host overlay).
What they made in homes stays the people's until a site retires it (below). Setting the
group back to `""` removes the files.

### Hosts only administrators log in to

`sshd_admins_only` (roles/sshd) makes a host the administrators': a controller or a
management host no person works on. Every account but root, the members of
`deepops_admin_group`, the last-resort accounts (`people_break_glass`), the cluster bot's
account where there is a bot and `sshd_admins_only_logins` (a vendor's or a service's account that logs in there) is shown
`sshd_admins_only_message` (sshd's `Banner`, sent before authentication; point it at the
login nodes) and refused (`DenyUsers *` in a `Match Group`/`Match User` block), asked for
no password or key. Root
stays as `PermitRootLogin` and `sshd_match` allow it, e.g. from a storage cluster's
servers only:

```yaml
sshd_settings: {PermitRootLogin: false}
sshd_match:
  - match: "Address 192.0.2.11,192.0.2.12"
    settings: {PermitRootLogin: true}
```

The run stops if a deployer (people.yml role `deployer`), or the login the run itself
comes in as, is none of these on the host. fail2ban's sshd jail (roles/fail2ban) counts no refusal by sshd's
policy (AllowUsers, DenyUsers, AllowGroups, DenyGroups) as a failure, nor a login PAM's
account stage refuses after the password or key was accepted (the SSH rate limit,
pam_slurm_adopt, nologin), which sshd logs as "Failed password" too. Before
turning it on, make sure people need nothing there any more (a password changed on that
host, a file only it holds).

### What retired scripts left in homes

`playbooks/utilities/home-leftovers.yml` removes what a retired login script or
installer generated in people's homes, by the rules in `home_leftovers`: one deepops
knows by name, or the site's own in the same form (roles/home_leftovers, its module says
what a rule takes: whole files, lines, marked blocks). `warewulf3-cluster-key` is what
Warewulf's `ssh_setup.sh` made: `~/.ssh/cluster` and `cluster.pub` (comment `Warewulf
Cluster key`, no passphrase), their line in `~/.ssh/authorized_keys`, and the
`# Added by Warewulf` block in `~/.ssh/config` (`Host *`, `StrictHostKeyChecking=no`).
Retire it only once host-based authentication has replaced it.

It runs on the one host given (`-e hostlist=`), for the roster's people only: each
home's named paths are looked at, the homes never searched. Each person's files are
read and changed by a process of that person's, never by root; an edit keeps the file's
mode and group and replaces it at once. Only what is still exactly as generated goes:
an edited block, a key with another comment or a passphrase, a key a configuration
still names (another host reached with it), and a path that is a link or someone
else's all stay and are listed. A person in `home_leftovers_except` is left alone.

```sh
uv run ansible-playbook -K playbooks/utilities/home-leftovers.yml -e hostlist=<home host> --check --diff
uv run ansible-playbook -K playbooks/utilities/home-leftovers.yml -e hostlist=<home host> -e home_leftovers_confirm=yes
```

The preview lists, per rule and path, how many homes lose each file or line and why
the rest stay (the diff shows only what goes). The record on the host,
`/var/lib/deepops/home-leftovers.jsonl` (root's alone), has per person and path what
went: the removed lines and blocks themselves, and of a whole file (a key) its digest
alone. Before removing a key, ask the sshd logs whether anyone logs in with it from
outside the cluster: they lose that way in.

## Signing in to Grafana with Slack

With `grafana_slack_client_id` set, Grafana lets people in with the Slack account the
roster names (`slack`, a member ID), besides the cluster's password. Slack says which
member of the workspace a browser belongs to; the roster says which account that is, and
both ways lead to the same Grafana user. Whoever is not on the roster is refused, and
someone taken off it is removed from Grafana at the next deploy.

1. Run `playbooks/slurm-cluster/grafana.yml` once: it writes the app's manifest,
   `/etc/grafana/slack-login-manifest.json` on the Grafana host (the app `<cluster>-login`,
   its redirect URL `<grafana_root_url>login/generic_oauth` and the `openid` scope Grafana
   asks for). An app of its own per cluster: a client and secret of its own, whose ID
   tokens are good for this Grafana alone.
2. At api.slack.com/apps, "Create New App", "From a manifest", the workspace, and paste the
   file (JSON). It needs no bot and no install. After a change of the Grafana address,
   paste the new file into the app's "App Manifest" page, or set `grafana_slack_app_id`
   (the A... ID on "Basic Information") with a manager app and the cluster does it
   ([cluster-bot.md](../slurm-cluster/cluster-bot.md#keeping-the-apps-as-their-manifests)).
3. From "Basic Information", set `grafana_slack_client_id`, and vault the client secret:
   `uv run scripts/deepops/vault_set.py grafana_slack_client_secret`. It is the "Client
   Secret" under App Credentials, never a token (`xoxb-`, `xoxp-`, `xapp-`): the deploy
   refuses a token there, which Slack would refuse at each sign-in (`bad_client_secret`).
4. Set `slack_team_id` (the T... in the address of Slack in a browser) and run
   `playbooks/slurm-cluster/grafana.yml`.

## Running it

- **People join, change or leave in `people.yml`.** One `deploy.py` applies it everywhere
  the roster reaches: `roster.yml` under the people tag (the account, the home, the Slurm
  association, the disk quota, the podman ID range, the chat IDs: each role's per-person
  tasks carry the tag, so no roster change replaces a container runtime under running
  jobs), and the playbooks of what reads the holders of a role the edit changed
  (`tests/people/test_people_tag.py` keeps both so). The
  change is in the directory then. Every node it ran on forgets its cached answers at once. Other nodes
  follow within `sssd_client_cache_timeout` (ten minutes), or at once after
  `sss_cache -E`.
- **A new person's first password** is made at the end of `people.py add --apply`, shown
  once, for the administrator to hand over; they change it with `passwd` on any node. Each
  deploy names who may log in and still has none, asked of the directory itself. For someone
  who lost theirs, on the directory's server:

  ```sh
  sudo directory-password <login>
  ```
- **Check a node:** `sssctl domain-status cluster` and `sssctl user-checks <login>`.
- **Restore** into an empty server (with [more than one](#more-than-one-server), only when
  all are lost: one alone fills itself at the next deploy):
  1. Stop slapd.
  2. `slapadd -n 0 -F /etc/ldap/slapd.d` from the newest `slapd-0-*.ldif.gz`, or
     `slapd-0.ldif.gz` of the newest `ldap/daily/<date>/` set at a destination (check
     it with `sha256sum -c SHA256SUMS` there first).
  3. `slapadd -n 1` from `slapd-1-*.ldif.gz` (or the set's `slapd-1.ldif.gz`).
  4. `chown -R openldap:openldap /etc/ldap/slapd.d /var/lib/ldap`.
  5. Start slapd and rerun the playbook.

  On 389 Directory Server: run the playbook (it makes the instance), then
  `dsctl deepops stop`, `dsctl deepops ldif2db userroot <file>` with the newest
  `dirsrv-data-*.ldif.gz` decompressed (or the set's `dirsrv-data.ldif.gz`) under
  `/var/lib/dirsrv/slapd-deepops/ldif/`, `dsctl deepops start`, and run the playbook
  again. The configuration dump is for reading what the instance had.

  Everything except the passwords comes back from the roster anyway.
- **Removing the directory:**
  1. Name `sssd_client` and `ldap_server` in `deepops_component_removals`.
  2. Set `directory_service` to the directory that replaces it.
  3. Clear `ldap_suffix`.

  The database stays: slapd keeps it at the purge, and moves it under `/var/backups`
  when installed again; 389's instance (`/etc/dirsrv/slapd-deepops`,
  `/var/lib/dirsrv/slapd-deepops`) stays and is taken up again (`dsctl deepops remove
  --do-it` deletes it). The daily dumps stay too.
