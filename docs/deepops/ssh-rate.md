# New SSH sessions per person on the login nodes

`roles/ssh_rate` limits how many new SSH sessions each person opens on a login node.
One SSH connection per command (a script or an agent running each command over its own
`ssh`, a file copied per connection, `watch` over ssh) makes sshd, PAM, logind and the
directory do a whole login each time, for everyone on the node. A ControlMaster
connection carries any number of commands and is counted once.

Switches: `slurm_enable_ssh_rate` (on `slurm-login`) and `server_enable_ssh_rate` (on
`server-cluster`), component `ssh_rate`, both on by default. Playbook:
`playbooks/generic/ssh-rate.yml`. Keep a root session open on the host while it runs,
and log in again from a new connection before closing it.

## The rule

| Setting | Default | |
|---|---|---|
| `ssh_rate_mode` | `refuse` | `warn` counts and shows, never refuses nor tells |
| `ssh_rate_refuse_sessions` | 100 | new sessions within the window that refuse a new login |
| `ssh_rate_window_minutes` | 10 | |
| `ssh_rate_block_minutes` | 10 | how long a first refusal lasts |
| `ssh_rate_block_factor` | 2 | how much longer each repeat block lasts (1: all alike) |
| `ssh_rate_repeat_hours` | 24 | a block within this of the last one's end is a repeat |
| `ssh_rate_block_max_minutes` | 1440 | the longest any block lasts |
| `ssh_rate_exempt_users` | the last-resort accounts (role `break_glass`) | never counted |

The warning level is `cluster_user_warn_fraction` of the refuse level, the level every
rule warns at; it is shown (`usage`, the bot, `SshSessionRateHigh` for the
administrators) and sent to no one (no notice ahead). Past the refuse level a new login is refused for `ssh_rate_block_minutes`.
A block that starts within `ssh_rate_repeat_hours` of the end of the one before is a
repeat and lasts `ssh_rate_block_factor` times as long as that one, up to
`ssh_rate_block_max_minutes`: 10, 20, 40, 80 ... minutes by default, as fail2ban grows a
ban (`bantime.increment`, `bantime.factor`, `bantime.maxtime`). A fixed length taught a
client nothing: one that reconnected as fast as it was let in spent two thirds of every
day refused, 100 blocks a day, and still made 10,000 logins, while its person never
noticed. A person who fixed it starts from `ssh_rate_block_minutes` again after
`ssh_rate_repeat_hours` without a block; the refusal says which repeat it is and how
long the next one lasts.
A client that keeps trying while refused (as many attempts as the refuse level within
the window) is kept out for another block, up to `ssh_rate_block_max_minutes` from its
start, so a person who stops is free when the block ends and only a loop stays out:
the sessions before a block never count toward the next one, even when the window is
longer than the block.

Never counted or refused: root, the system's accounts (below `UID_MIN` of
/etc/login.defs, and deepops' service accounts above it: `cluster_tools.accounts`),
`ssh_rate_exempt_users`, every PAM service other than
sshd (sudo, su, cron), and everything over an open connection: the channels of a
ControlMaster connection, scp, rsync and sftp through it, and open sessions.

## How it works

`cluster_tools.ssh_rate` is the one decision, run by `pam_exec` from a pam-auth-update
profile (`deepops-ssh-rate`, through `roles/pam_profile`, the only writer of the
`common-*` files): at session open it records the time in the person's file under
`/run/deepops/ssh-rate` (root's, a tmpfs, locked), and at account time it decides. The
gate (`/usr/local/libexec/ssh-rate-gate`) acts on sshd alone, runs the decision under a
2 second timeout and makes only its refusal (exit 77) a failure: an error, a timeout or
a missing interpreter lets the login in. The PAM line runs the gate through `/bin/sh`
only when it is there and executable, so a missing gate lets every login in too.
pam_exec has no timeout of its own: the gate, the decision and its interpreter must be
on local disk, and the role refuses to deploy when one is on NFS or another network
filesystem. A refusal is logged (`journalctl -t ssh-rate`). fail2ban (`roles/fail2ban`)
never counts one toward a ban: sshd logs it as "Failed password" too, but PAM's
account stage, which runs only once the password or key was accepted, marked the
login first, and the sshd jail lets a failure of a marked login go.

What a refused person sees: sshd sends the message (`새 SSH 접속 차단: ...`,
with the limit, when it opens again, which repeat it is and the docs link) as the login banner and then
closes the connection, for a password and a key login alike (OpenSSH 9.6 auth2.c sends
PAM's account messages as a banner before "Access denied ... by PAM account
configuration"); a client that hides banners (`-q`, `LogLevel ERROR`)
shows only "Connection closed". So a refusal is never silent:

- the person gets a DM when it starts, and again only once no block of theirs was seen
  for 15 minutes (`slurm-usage-report --ssh`, every 5 minutes on the report's host);
- the administrators read it in the notices' daily record (`slack_dm_log_channel`), and the
  dashboards show the alert `SshLoginRefused` (`SshSessionRateHigh` at the warning level);
- `usage`, `/<cluster> usage` and the bot's Home tab show the row
  "SSH 접속 빈도" (cluster_tools.rules `ssh-rate`).

A timer (`ssh-rate-metrics`, every minute) publishes each person's count and any
refusal (`ssh_rate_new_sessions`, `ssh_rate_blocked_until_seconds`, and
`ssh_rate_block_repeats`, its place among the repeats; the count and the
time only, never an address) with the thresholds, which the alerts, the notices and
the rule all read. `SshRateMetricsStale` fires when they stop coming in, and that is not only
a gap in a chart: the timer asks for all that the decision stands on, the configuration and
the site facts (`/etc/cluster-tools/cluster.json`, which accounts are a service's), and a
decision that cannot run lets everybody in.

## Lifting a block

An administrator lifts one person's block, with its repeats and counts, on the login
node that refused it:

```bash
sudo /usr/local/libexec/ssh-rate /etc/cluster-tools/ssh-rate.json lift <login>
```

## A flood, by address

`roles/ingress_policy` drops new SSH connections from one address outside the cluster's
networks past `ingress_policy_ssh_new_per_minute` (600; burst
`ingress_policy_ssh_new_burst`, 200; 0 turns it off), counted in `dropped_ssh_rate`. It
is a ceiling against a flood only, far above what a lab behind one address opens; the
per-person limit is this role's.

## Slurm's own limit

slurmctld already limits how fast each user may send it requests (`SlurmctldParameters`
`rl_enable`): `watch -n 0.5 squeue` gets slower answers, never more of them. People
watch the queue with `sq -i <seconds>` instead.

The cluster commands (`sq`, `qos`, `usage`) read Slurm's nodes, partitions and jobs
through one read per host, made by a service its socket starts as an account of its own
and reused for `cluster_tools_slurm_share_max_age` seconds (2, the shortest interval
`sq -i` takes; 0 none; `cluster_tools.slurm_share`, `roles/cluster_tools`): people
running `sq` together, `watch sq` included, cost slurmctld one read every 2 seconds.
Where `PrivateData` hides nodes, partitions or jobs, each command reads Slurm itself.
