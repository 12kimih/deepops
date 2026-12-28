# The shared space

`roles/shared_space` (switch `slurm_enable_shared_space`, off by default) lays out the
shared part of `/home` on the home server, the first `slurm-nfs` host, where `/home` is
local. The settings are `roles/shared_space_defaults`' (the role, the directory roles and
the cluster bot read them):

| Path | What it holds | Who writes | Whose space |
|---|---|---|---|
| `/home/shared/datasets`, `models`, `containers` (`shared_space_data`) | Data many people read: public datasets, model weights, container images | The account `shared` (`shared_space_writer`), whose home `/home/shared` is | One budget, `shared_space_data_budget` (20T), below |
| `/home/shared/projects/<name>` | A collaboration folder (`place: home`, the default) | Its owners and members | Each file counts to its writer's quota |
| `<scratch_space_root>/projects/<name>` | A collaboration folder on the scratch space (`place: scratch`, made by `roles/scratch_space` on the scratch server with the same groups and ACLs, `folders.yml`) | Its owners and members | Each file counts to its writer's scratch quota; files unused past the stale period go as everywhere on the scratch space |
| `<project_disks_root>/<name>` (`/projects/<name>`) | A collaboration folder that is a disk of its own (`place: disk`, below) | Its owners and members | The disk's |

A project's `place` in the roster (`home`, `scratch` or `disk`) says where its folder
lives; the cluster bot's new-project form offers the first two. Wherever it lives, it is
found at `/home/shared/projects/<name>`: for one elsewhere that is a link to it.

`/home/shared` is the account's home as `/home/<login>` is anyone's (`shared_space_root`
reads it from `system_accounts`); it stays root's, so the account can rename nothing at
its top. No person may be called `shared`: a login that is a service account's name is
refused (roles/people), and the roster's `reserved_logins` keeps the bot from proposing
one.

## Shared data

Read-only to everyone, writable by `shared` alone (mode 2755). Read models by their
path; keep `HF_HOME` (tokens) in your own home.

**Asking for it.** `/<cluster> data` in Slack opens a form: the kind (datasets, models,
containers), a name (the folder), the public https URL, the size and what it is for, and
the sha256 when the source gives one. The bot refuses an existing name or a size the
budget cannot take (counting downloads still running); otherwise an administrator
approves it in the administrators' channel. Then the home server's
`cluster-shared-data` (`cluster_tools.shared_data`, the bot's service there through
`roles/cluster_bot_access`) checks it again and starts the download as a transient
systemd unit running as `shared`, at a low CPU priority, into
`/home/shared/<kind>/<name>/`. The requester gets a DM when it is there or failed.

- Public sources only: `https`, no credentials in the URL, a host that resolves to
  global addresses alone (never a private, loopback or link-local network), every
  redirect checked the same way, and the connection made to the address checked (TLS
  still verifies the name; no proxy from the environment); `shared_space_data_sources` limits the hosts (each and
  below it) when set.
- The file is kept as published: an archive stays packed (many small files on the
  shared filesystem slow everyone; jobs unpack into their own `/tmp`). Its sha256 is
  checked when one was given, and it may not grow past the size asked (plus 10%).
- The ledger, `/var/lib/shared-data/ledger.json`, records each entry: who asked, from
  where, the size, the checksums, when it came and the uses people recorded.
- Never on `/scratch`: the shared data is kept, the scratch space is cleaned.

**What someone already has.** Published data in a person's home becomes shared data
without a second download, when they ask for it: only what was published, as it was
published; what they made from it (renders, features, their own records) stays theirs.
An administrator writes the manifest of the publication, with the strongest proof the
publisher gives of each file (`scripts/deepops/data_manifest.py`), and moves the files it
names:

```sh
uv run scripts/deepops/data_manifest.py hub datasets/OWNER/NAME > /var/tmp/manifest.json    # the Hugging Face Hub
uv run scripts/deepops/data_manifest.py url https://HOST/PATH/FILE > /var/tmp/manifest.json # one file over https (S3)
uv run scripts/deepops/data_manifest.py files https://PAGE FILE... > /var/tmp/manifest.json # behind a sign-in or a form
sudo cluster-shared-data /etc/cluster-tools/shared-data.json adopt datasets NAME /home/<login>/<folder> /var/tmp/manifest.json <login> [--part]
```

| Source | Proof of each file | What verify proves |
|---|---|---|
| `hub` | git's name for it (the LFS pointer's, which holds the sha256) | The copy is the publisher's, byte for byte |
| `url` | Its S3 ETag (the MD5, or the MD5 of its parts' MD5s and their count) | The same, where the server is S3; another server's ETag proves nothing and the file counts as `files` |
| `files` | None: the publisher gives no checksum | Its sha256 is recorded, and a zip archive's members pass their own CRC-32s (a copy cut short or changed fails them) |

- `<folder>` holds each file at its published path (a Hub download's `--local-dir`, or the
  folder the file was downloaded into), of its published size, a plain file of the
  person's with no second name; otherwise nothing moves.
- `--part` takes the published files the folder has and leaves the rest out: a selection
  of a large publication (a training set's objects out of a whole repository). The entry
  records how many the publication has (`of`); a file the folder has that is not as
  published still stops the run.
- The move is a rename: at once, whatever the size. The folder is then the publication as
  published (`load_dataset("/home/shared/datasets/NAME")` reads a Hub dataset as the Hub's).
- A link stays where each file was, so what its owner runs goes on, and whatever else is
  in the folder stays the person's.
- A unit of its own (`shared-data-datasets-NAME`) then reads every file, at 192 MiB/s at
  most, and checks it against its proof; the ledger's `verified` says the result and how
  many files had no proof but their own (`unproved`).
- The unit is collected when it ends, failed or not, so the hourly metrics export the
  ledger's result per entry (`{part, user}`, the user its requester):
  `shared_data_verified_bad_files`, the files that differ or fail their own checks
  (`SharedDataVerifyFailed` at once: the requester downloads it again, or an
  administrator removes it), and, for an entry no verify finished,
  `shared_data_unverified_since_seconds`, when it was adopted
  (`SharedDataNeverVerified` after 8 days). A verify cut short goes on where it was when
  started again:

  ```sh
  sudo systemd-run --collect --unit=shared-data-datasets-NAME --uid=shared --gid=shared --property=RuntimeMaxSec=7d \
    /usr/local/sbin/cluster-shared-data /etc/cluster-tools/shared-data.json verify datasets NAME
  ```
- A gated repository's terms hold for everyone who reads the copy.

**The budget.** `shared_space_data_budget` (20T) covers all the data directories
together. Until `/home` has project quotas, `shared-data-metrics.timer` (hourly) exports
the usage as the disk quota metrics' project series (`project="shared-data"`, hard = the
budget, warn = `cluster_user_warn_fraction` of it), so the daily disk report lists it,
puts it on the card once past the warn level, and `DiskQuotaProjectOverWarnLevel`
fires. Once `/home` has the project feature (disk-quota.md), give the data directories
their project with `block_hard: "{{ shared_space_data_budget }}"` in
`disk_quota_projects` and set `shared_space_data_quota: true`: the kernel then enforces
the same figure and disk_quota exports it instead.

**Whose it is.** Nobody is written down as the data's owner: a space many people fill
has no one owner, and a name kept by hand goes stale. The ledger already says who asked
for each entry, so each `<kind>/<name>` is its requester's
(`disk_quota_project_part_bytes{part, user, held}`, hourly with the usage):

| `held` | Whose | What follows |
|---|---|---|
| `person` | Its requester, an active person of the roster | Shown in their `usage storage` ("shared data of yours"); counted when the budget is under pressure |
| `left` | Its requester left | Stays; unused, it is told to the administrators (`SharedDataUnused`, below); `PeopleFilesDueSoon` and `PeopleFilesDue` list it with the leaver's other files |
| `site` | The site's own: `shared_space_data_declared`, and the model cache's hub when it lies under a data directory (roles/model_cache_defaults) | Nothing: its role answers for it |
| `none` | Nobody's: no entry records it, so it was put there by hand | `SharedDataUnlisted` to the administrators after a day (ask for it through the bot and remove the copy, or declare it) |

When the data reaches the budget, the people told are the active requesters whose
entries are the larger half of what people hold, the largest first
(`shared_data.ANSWERING`, exported as `disk_quota_project_owner`): the disk DM (when it
starts, and again only after it cleared) names the project and lists their own entries
with sizes. Past the warn
level the daily disk card names the project and nobody gets a DM. A requester of a small entry is told nothing and still sees the
project's standing beside their entries in `usage storage`. With no entry of an active
person, `DiskQuotaProjectOverWarnLevel` is the administrators'.

**Cleanup.** The cluster's one rule for unused files, as on `/scratch`: an entry nobody
used for `shared_space_data_stale_days` (`cluster_user_stale_days`, 60) gets a notice,
a DM to its requester; used again within `shared_space_data_grace_days`
(`cluster_user_grace_days`, 3) the notice is over, otherwise the bot removes the entry
and tells the requester and the administrators.

What counts as use is an open of any of the entry's files, on any host that mounts the
data. A read over NFS reaches the server only when the node does not have the file in its
page cache: nfs(5), "File timestamp maintenance": "application reads, which normally
update atime, are not reflected to the server where a file's atime is actually
maintained". By the files' access times alone a model that jobs read every day from nodes
that keep it cached would look unused. So every host that mounts the data runs the open
watch (`roles/shared_data_watch`, component `shared_data_watch`, on the switch
`slurm_enable_shared_data_watch`, which follows `slurm_enable_shared_space`): it marks each directory of the data with fanotify and
records when a process on that host last opened a file of each entry, without opening
anything itself (the events carry file handles, no NFS request of its own). It exports
`shared_data_watch_last_open_timestamp_seconds{entry}`, and the cleanup takes the newest
over all hosts from Prometheus (the listing's `clock` is `watch`), never earlier than the
files' own times or the entry's arrival. Whatever the watch cannot vouch for counts as
opened now, so nothing is judged unused early: every entry at its first start, after a
stop it did not record or one in the same boot, or while a person's process already ran
when it started; every entry when its event queue overflowed; an entry with a directory
it could not mark (`SharedDataWatchUnmarked`), at every rescan. The clock is known only
while every host of the watch reported within ten minutes; one not heard from
(`SharedDataWatchSilent`, `SharedDataWatchNeverReported`) makes it unknown
(`clock_known` false, `shared_data_clock_known` 0, `SharedDataCleanupClockUnknown`), and
the bot sends no notice and removes nothing until it reports again. A host taken out of
service for long goes out of the inventory's NFS client group, or the cleanup waits for it.

A cluster with a host whose kernel cannot watch (Rocky Linux 9) sets
`slurm_enable_shared_data_watch: false` for all of its hosts: beside the others' watch, what
that host opened would look unused.

Where the watch runs nowhere (no Prometheus named, or the switch off), use is read from
the entry's files, the latest of their access, modification and change time
(`cluster_tools.cleanup`). That needs the filesystem to record reads: `/home` mounted
`relatime` (with `lazytime`), never `noatime` (`host_baseline_mount_options`); the
service reads the mount table each time it lists (`cluster_tools.cleanup`
`clock_known`), and the cached reads above go unseen there. The notice and the grace period cover
it, and nothing is lost for good: the ledger keeps the source and the checksum, so a new
request brings the same file back. A removal that fails is told to the administrators
once per reason; the rounds keep retrying.

An entry nobody used for `shared_space_data_stale_days` (the clock above) is told to the
administrators, `SharedDataUnused`, whatever the cleanup's mode: the metrics export each
finished entry's last use as the bot's last listing judged it
(`shared_data_last_used_timestamp_seconds{part, user}`, none while the clock is unknown)
and the time after which it counts as unused (`shared_data_stale_seconds`). The data is
shared and kept: whether an unused entry stays is the administrators' to decide.

`shared_space_data_cleanup` is the cleanup's mode (`cluster_tools.enforcement`):
`off` (the default) sends no notice and removes nothing; `enforce` removes; `report` sends the requester nothing (a DM only of what is done), tells the administrators once,
`shared_space_data_grace_days` after the entry was first due, in a day log of
its own (the data removal preview; what is removed goes in the data removal log), each
entry it would have removed, and removes nothing (the service refuses a
removal on anything but `enforce`). On
`enforce` the entry gets a notice first and goes `shared_space_data_grace_days` after
the notice reached its requester. A notice that fails, in Slack or
before it (a requester not linked to Slack), is tried again each round and the entry
stays; once its grace would have passed, the data removal log says once that it is kept
for want of a delivered notice. The wait is `cluster_removal_requires_notice`
(true), refused with the cleanup on `enforce` where the cluster tells nobody
(`cluster_person_notices` false); false, for a site that tells its people another way,
waits on no notice: the entry goes its grace after it was first due. The same holds after a pause: a notice of
a removal stands only while every round since judged on `enforce`, so once the cleanup
was `off` or `report`, or the clock unknown, for a round, the entry gets a fresh notice
before it goes.

**Alerts** (`roles/prometheus` rules `shared-space.yml`): `SharedDataUsageStale` and
`SharedDataUsageNeverReported` when the hourly export stops (the report's figures go
old). The cleanup is the bot's `shared-data` round (`cluster-bot-shared-data.timer` on
the bot's host, `docs/slurm-cluster/cluster-bot.md`), which runs whether or not Slack
answers; `ClusterBotRoundStale` (`roles/prometheus` rules `cluster-bot.yml`) fires when it
has not done all it had to for 3 hours: the ledger could not be read, or a removal due
failed.

## Collaboration folders

A project has three roles, as GitHub, GitLab and Google Groups have:

| Role | Files | May also |
|---|---|---|
| owners (one or more) | read and write | add and remove people, change roles, approve join requests, change the purpose, ask to close it |
| members | read and write | leave |
| viewers | read | leave |

Each project is two cluster groups, published by the directory with the others
(`directory_groups_all`, NIS or LDAP), so they mean the same on every node and inside
jobs: `<name>` (owners and members) and `<name>-read` (viewers). The folder is
`root:<name>`, mode 2770, with ACLs: whatever anyone adds stays the group's to change
whatever their umask, and `<name>-read` reads everything. A role change is a group
membership change and never touches a file, however large the folder. There is always
an owner: the last one can neither leave nor step down.

The projects live in the people roster, `projects` (`config.example/people.yml`),
checked with it (active people only, one role each, GIDs no person's own group has),
and reach the
roles as `shared_projects: "{{ people_roster.projects | default({}) }}"`.

### In Slack (the cluster bot)

| Who | What | How | Decided by |
|---|---|---|---|
| anyone | start a project (they own it), with other owners, members and viewers | `/<cluster> project`, or the Home tab's "새 공동작업 폴더" | an administrator |
| anyone | join a project as a member or a viewer | Home tab, "참여 요청" | any one of its owners (a DM with buttons) |
| an owner | add someone, change their role, take them out | Home tab, the project's menu | at once |
| an owner | change the purpose | the project's menu | at once |
| an owner | close the project | the project's menu | an administrator |
| anyone in it | leave | the project's menu | at once |

Each request becomes a pull request on the roster (`cluster_bot.projects`); "at once" means
the pull request opens without waiting for anyone, and an administrator reviews it as they
merge. Once it is merged and deployed (`deploy.py`: the groups, then
the folder), everyone whose role changed gets a DM saying so and that a new login applies
it. The Home tab lists each person's projects with their role, the path and the people.
A new project's GIDs are the lowest free from `shared_projects_gid_min` (50000), past the
site's other cluster groups.

A project closed keeps its folder and files (its groups go); every run of the role lists
such folders, for an administrator to move to an owner's home. Nothing here is ever
removed by a deploy, nor when the switch is turned off.

### A disk of its own

A project that brings its own storage (a server with a data disk that joins the cluster) is
a project whose `place` is `disk`: the whole filesystem is its folder. Nothing on the disk
is copied, moved or changed but the folder at its top, which gets the project's group, mode
2770 and default ACLs as every collaboration folder does; what is there already keeps its
owners and modes, so check first that the owners' numbers are those the cluster gives them
(`roles/project_disks`, `playbooks/slurm-cluster/project-disks.yml`).

1. On the host that holds the disk, mount it at `/projects/<name>` in `/etc/fstab`, by its
   UUID, with `nofail`. No role formats or mounts it.
2. The inventory: that host in `[project-server]` and `[slurm-nfs]`.
3. Its `host_vars`: `nfs_exports` with `/projects/<name>`, beside any other export of its.
4. `nfs_mounts` for the whole cluster: `{mountpoint: /projects/<name>, server: <host>,
   path: /projects/<name>, required: false}`, so a restart of that one host does not take
   every node out of Slurm (slurm-nfs.md).
5. The roster: the project with `place: disk`; then `deploy.py`.

The disk has no quota of its own per person: `HostDiskAlmostFull` and `NfsExportFilling`
warn as it fills. The scratch space's cleanup and the shared data's do not reach it.

## Turning it on

1. `slurm_enable_shared_space: true`, and `shared_projects` as above.
2. The groups first: `playbooks/generic/authentication.yml` (or `playbooks/roster.yml --tags people`), so the
   project groups resolve on the home server.
3. `playbooks/slurm-cluster/shared-space.yml -l <home server> --check --diff`, then
   without `--check`.
4. For Slack requests: the cluster bot with its GitHub App (cluster-bot.md); its one
   command's `project` subcommand comes with the generated manifest.
5. For shared data requests, the cluster bot (it reaches the home server's
   `shared-data` service; run `playbooks/generic/cluster-bot.yml` after this playbook
   so its key is authorized there). For the budget as a kernel limit, the project
   quota above once `/home` has the project feature.
