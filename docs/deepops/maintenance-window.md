# Maintenance windows

A maintenance window is stated once, in the site's schedule, and carried out at its
start by the cluster itself, once an administrator has confirmed it. Nothing in it waits
for a person to be awake at the start: the reservation, the run, the lines in Slack and
the proof that people can log in again all come from the same two times, and a window
that was announced and then not prepared, not confirmed or not run is an alert.

`roles/maintenance_window` (`playbooks/utilities/maintenance-window.yml`) installs it on
the host the works are done on (by default the first Slurm controller, which must be a
Slurm client). The tool is `cluster_tools.maintenance_window`.

## Stating a window

The schedule (`<config>/schedule.yml`) holds what the site announced. A value is one of:

| Value | Meaning |
|---|---|
| `2030-01-09` | a day |
| `2030-01-09T10:00` | a day and an hour |
| `{start: 2030-01-09T02:00, end: 2030-01-09T03:00}` | a window: its end is the latest it is meant to take, and it ends when its works do |
| `{after: downtime}` | the end of the window `downtime`, as scheduled |

`after` ties a setting to a window without restating its hour, so moving the window
moves it too. It is the window's scheduled end whatever the run then does: a window
that is cancelled, cut short or runs long does not move what follows it.

The roles read the schedule through `plugins/filter/schedule.py`, the user docs through
`scripts/docs/site_facts.py` (`dates`, `times`, `windows` of the site data), so the
notice's day and hours and the reservation cannot differ:

```yaml
# <config>/schedule.yml
downtime: {start: 2030-01-09T02:00, end: 2030-01-09T03:00}

# <config>/group_vars/slurm-cluster.yml
schedule: "{{ lookup('ansible.builtin.file', inventory_dir ~ '/schedule.yml') | from_yaml }}"
maintenance_window_start: "{{ (schedule | schedule_window('downtime')).start }}"
maintenance_window_end: "{{ (schedule | schedule_window('downtime')).end }}"
maintenance_window_title: "`/home` 점검"
maintenance_window_works:
  - {kind: move_to_owners, source: /home/data}
  - {kind: private_dirs}
```

No window: leave both times empty (or pass `-e maintenance_window_state=absent`). The
reservation goes and the timer finds nothing to do.

## The works

Each work is a kind the tool knows, with what is the site's to say; the rest comes from
the role that already holds it (`plugins/filter/maintenance_window.py`).

| Kind | What it does | What it needs stopped |
|---|---|---|
| `move_to_owners` | each top-level entry of `source` renamed into its owner's home, `<home>/<login>/from-<source's name>/<entry>`; the source removed once empty. `cluster_tools.move_to_owners`, the module `playbooks/utilities/move-to-owners.yml` runs too | the running jobs whose working directory, script, output or error file is `source` or below it: what Slurm knows of where a job works. A job that only reads there by a path inside its script is not known, and not cancelled |
| `private_dirs` | each login's own `/tmp` and `/var/tmp` from then on (`roles/login_private_dirs` with `login_private_dirs_activation: window`): the settings pam_namespace reads are written and seen to work (a new session of each of `maintenance_window_login_users` must see its own instance; settings that do not work are taken back), then each person's own entries of the shared directories are renamed into their instance, so every path they use stays; so is each person's entry of a directory that holds one per person and is not theirs (`login_private_dirs_nested`: enroot's containers, `/tmp/enroot-data/user-<uid>`, in a directory of root's), into the same place in their instance | the login sessions of everyone but the accounts that keep the shared directories, ended by the work itself once the settings are seen to work and before anything moves, a detached tmux or screen included |
| `by_hand` | what the administrators do on the nodes themselves (`what`, a few words: a driver branch, firmware, a kernel every node reboots into). The run at the start never carries it: it stops every job and calls the administrators, whose `maintenance-window CONFIG works` once it is done is the statement that it is, and opens the cluster. The window's end opens it too, the work said not done: those doing it keep it closed with `maintenance-window CONFIG extend MINUTES`, and nobody doing it is no reason to keep everyone out. A node left half through it is the administrators' to drain. It needs no rehearsal | every job: the nodes are reserved |

The window stops the union of what its works need stopped, and nothing more. A window
of these two works ends a few jobs and the login sessions, and takes minutes. The Slurm
reservation over the nodes (flags `MAINT`, `IGNORE_JOBS`, for `maintenance_window_users`,
root by default: the administrators' test jobs run in it with
`sbatch --reservation=<maintenance_window_name>`) is made only when a work needs every job
stopped. That is Slurm's way to close a cluster for maintenance (Slurm's reservations
guide, a full-system reservation with `flags=maint,ignore_jobs nodes=ALL`: "The "maint"
flag is used to identify the reservation for accounting purposes as system maintenance"):
the partitions stay `UP`, so people go on submitting and their jobs wait for the end, and
no job starts that would still run at the start. Closing it by partition state instead
(`INACTIVE` refuses every submission, `DOWN` keeps the jobs queued but takes no account of
the window's end) or by draining nodes (which says a node is unwell, to the health alerts
too) leaves the window unknown to Slurm.

The private directories are switched in an order that leaves no session looking at the
shared `/tmp` while its entries move out of it: the settings first (a session opened
from then on is private), the proof with a new session of each sample login (settings
that do not work are taken back, with nothing ended and nothing moved), then every
session still open ended (their processes are waited for, 30 seconds at most), then the
entries moved. Someone who logs in during those
seconds finds their own, empty `/tmp`, and their entries appear in it. A whole tree
under a top-level entry (a workspace under `/var/tmp/<login>` with its virtual
environments and git worktrees) moves by that one rename and is at the same absolute
path in the person's next login, so what is stored inside it still points right;
outside a login (a service, cron, another account) that path is gone, so nothing a
service runs from may live there.

What runs outside a login session is not ended: a person's cron job, a web
service's per-user server. No session stack gives it a directory of its own, so it keeps the shared one,
without its owner's entries, which moved. The window's closing note to the
administrators names whose processes these are. An entry moves only when an account
that logs in owns it: one of the system's range, without a login shell, excluded or
unknown stays.

An entry that cannot move stays, and is said: one whose owner is not an active person of
the roster, whose destination exists, or whose owner's home or folder there is a link or
another's (`move_to_owners`: the move runs as root where its owner writes); one of
root's or a system account's, or whose name the instance already holds (`private_dirs`);
one that cannot be read or renamed (a mount point, a dead FUSE mount). The rest move. A
move cut short leaves the work not done, and takes the settings back (no login opens
on an instance its entries never reached): the administrators are called, and another
window carries it again.

## The go-ahead

A window that takes anything runs only with a person's go-ahead for it, given before
its start on the host:

```bash
sudo maintenance-window /etc/cluster-tools/maintenance-window.json confirm
```

It records who gave it, for this start, end and these works: a window moved, lengthened
or given another work needs it again. From a week before the start
`MaintenanceWindowUnconfirmed` asks the administrators for it. At a start not confirmed
the run calls the window off: nothing is cancelled, ended or carried, the reservation is
removed, the status channel says the cluster stays open, and the administrators hear
why; its works end not done (`MaintenanceWindowWorkNotDone`), for another window. A
window on `report` takes nothing and asks for none.

Nothing the window takes (a cancel, an end of sessions, a work, an extension) is taken
without that go-ahead for the window as it stands, before its start, past its end or once
it is over, whoever asks, `works` included, and whatever the tool's state file says. A
window whose works or end change once it is under way has lost its go-ahead: it takes
nothing more and keeps its reservation until the end that was confirmed, since a work may
be half done on the nodes. The administrators are told once what was done and what not;
`confirm` goes on with it as it is now, `call-off` opens the cluster, and the end that was
confirmed opens it as any window's does.

A schedule entry is not the go-ahead. The window is stated, and announced, days or
weeks ahead; the go-ahead is given by a person who knows it is still wanted, close
enough to it to remember. On 2026-12-21 a window stated and announced a week before
started at its hour while the person responsible had forgotten it, and nothing had asked
them again.

### At short notice

A repair that cannot wait takes the same way, with a start a few minutes ahead: the
times and the works in the config (or for this run alone, with `-e
maintenance_window_start=... -e maintenance_window_end=...`), the playbook, then
`confirm`. The reservation keeps new jobs out at once, the people whose jobs it will
cancel are told by DM, and the status channel gets the line of what is coming, its start
and its end. Move an end that will not hold with `extend`.

## What happens at the start

A timer looks every minute (`maintenance-window.timer`, `maintenance_window_interval`). Before the start it tells,
by DM, the people whose jobs the window will cancel: once when the window is first seen
and once a day before. A day and an hour before a confirmed start the status channel
hears of it again. At a confirmed start the run:

1. says the start in the status channel (`maintenance_window_channel`);
2. cancels the jobs the works need gone, each marked first as the cluster's cancel (its
   `AdminComment`, as `cluster_tools.ladder` marks one, so Slurm's end mail stays out of
   it), and tells each person by DM which of theirs it cancelled, once;
3. carries each work in order, each only once what it needs stopped is seen stopped.
   Before a work, Slurm is read again: a work is skipped when Slurm does not answer or
   still lists one of its jobs running (the cancel refused, or a job still there after
   five minutes). A work ends the login sessions it needs ended at the step its
   own order asks (never the session that carries the run, never a system account's),
   and goes on only when every one ended: loginctl silent or refused, or processes that
   outlive the kill, skip it with its settings taken back and nothing moved. A work
   that finds anything unexpected is skipped: nothing is repaired, and the works after
   it are not carried. A skipped work is `MaintenanceWindowWorkNotDone` once the window
   is over;
4. finishes: proves that logins work (an SSH server answers on each of its ports, and
   each of `maintenance_window_login_users` can read their key file), removes the
   reservation, and says the end. The cluster is open as soon as the work ends.

A work that begins within ten minutes of the window's end first extends the window by
`maintenance_window_extend_minutes` and says so; past the end none begins, and the window
finishes and opens. A run that cannot end well (a fault of
the tool, logins not proven) holds: the window's end moves `maintenance_window_hold_hours`
out, and again for as long as it is held (never once its end is past: Slurm has let the
jobs in), the administrators' group is mentioned in their channel, and
`maintenance-window <config> works` finishes and opens once someone has seen to it. A window whose works were
never run or never said done by its end is not held: it finishes and opens (see
`by_hand` above).

`maintenance_window_mode` is every enforcer's switch (`cluster_tools.enforcement`):
`enforce` (the default) does all of the above. `report` runs the same steps and takes
nothing: no reservation is made, no job is cancelled, no session ended and no work
carried. The jobs it would cancel, the sessions it would end and what would refuse each
work are listed for the administrators, nobody is sent a DM (a DM
only of what is done), and every line people read carries the words that say nothing
is taken yet (`enforcement.REPORT_ONLY`). The works end not done, so `MaintenanceWindowWorkNotDone` fires
once the window is over, as it should: what was announced did not happen. No window at
all is `maintenance_window_state: absent`.

One process carries a window at a time (a lock beside the state file): while an
administrator's `works` runs, the timer does nothing, and `works` refuses while a run of
the timer is under way, naming it.

The run never touches sshd, its settings or the PAM stack, and refuses no login. It runs
from the local disk (`/usr/local/lib/cluster-tools`, `/etc/cluster-tools`,
`/var/lib/deepops/maintenance-window`), as a system unit.

## Rehearsal and arming

```bash
ansible-playbook -K playbooks/utilities/maintenance-rehearsal.yml
```

runs the same tool as root on a tree made for it and removed after: both kinds of work
(with a stand-in, under its own name, of each directory that holds one entry per person),
then a move whose destination exists, which must refuse and leave the entry where it
was. No job, session, reservation or Slack channel is touched. A rehearsal asks for no
go-ahead, so its config is refused unless every place it writes in or takes from is in the
directory of its own state file and none of it (its name, its paths, its settings file) is
the live window's. The private directories
are rehearsed for real: pam_namespace is given the tree's own `tmp` for the time of the
rehearsal, and a new session of the account running the playbook must see its instance
there, so the PAM profile must be on first (`playbooks/generic/login-private-dirs.yml`
with `login_private_dirs_activation: window`, which changes nothing for anyone until
the window). It records the kinds it carried (`rehearsed.json` in the state directory).

A window's works are armed only when each of their kinds is in that record. Unarmed,
the run at the start stops what the works need stopped, calls the administrators, and
waits for `maintenance-window <config> works`; at the window's end it finishes without
them. Run the rehearsal, then `maintenance-window.yml` again.

## Commands

| Command | |
|---|---|
| `maintenance-window <config> check` | what would refuse each work now; changes nothing |
| `maintenance-window <config> needs` | what the works need stopped, as JSON |
| `maintenance-window <config> works` | what it takes, said, then the works and the finish; on a window whose start never ran (`MaintenanceWindowNotRun`), the start's line and cancel first. Refused without the go-ahead, before the start, past the end and once the window is over |
| `maintenance-window <config> confirm` | the go-ahead for the window as it is set (above); once its start has run, only for one changed since |
| `maintenance-window <config> extend MINUTES` | a confirmed window under way ends MINUTES past its end, said in the status channel |
| `maintenance-window <config> call-off` | the window ended as it stands: nothing more stopped or done, the reservation removed, the administrators told what was done and what not |
| `maintenance-window <config> tick` | what the timer runs |

`<config>` is `/etc/cluster-tools/maintenance-window.json`.

## Alerts

`roles/prometheus/files/rules/maintenance-window.yml`, from the tool's metrics
(`maintenance_window_*`):

| Alert | When |
|---|---|
| `MaintenanceWindowUnreserved` | a window that needs every job stopped has no reservation covering it |
| `MaintenanceWindowUnconfirmed` | a window starts within a week and nobody confirmed it |
| `MaintenanceWindowUnarmed` | a window starts within a day and its works are not armed |
| `MaintenanceWindowNotRun` | the start passed and no run began |
| `MaintenanceWindowHeld` | a run held |
| `MaintenanceWindowWorkNotDone` | the window is over and a work was not done |
| `MaintenanceWindowNotLoaded` | the schedule's window is not the one its host holds |
| `MaintenanceWindowStale` | the tool has not looked for 20 minutes |

## The announcement

The user docs' notice is the announcement; the cluster bot posts it. This role posts
nothing in the announce channel. The site data carries the window's times (`windows`)
and where its lines are said (`events.maintenance`), so the notice and the channel's
guide state them from the same source.
