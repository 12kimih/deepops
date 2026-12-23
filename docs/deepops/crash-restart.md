# A host that starts again by itself

What brings a host back after each way it can stop, and what does it:

| What happened | What starts it again |
|---|---|
| The power came back after a cut | The BMC's power restore policy (`bmc_power_restore_policy`, [BMC](bmc.md)), then every service by its unit |
| The kernel panicked | The kernel itself, `crash_restart_panic_seconds` later (10); where kdump is on, after the crash dump |
| The system froze: nothing runs, nothing answers | The hardware watchdog, once the system manager was not heard for `crash_restart_watchdog` (5 minutes) |
| A Slurm node answers neither Slurm, a ping nor SSH | The controller, through the node's BMC ([`node_recovery`](../slurm-cluster/README.md)) |
| A service failed | systemd, by the unit's own `Restart=` |

`roles/crash_restart` (`playbooks/generic/crash-restart.yml`, part of every deploy) sets the
second and the third on every host. It takes effect at once, without a reboot.

## The watchdog

A hardware watchdog is a timer that resets the machine when it runs out. systemd writes
to it at least twice per `crash_restart_watchdog`, so it runs out only when the system
manager itself no longer runs: a load, a slow disk or a full memory does not stop it for
minutes. The role uses the chipset's watchdog where the host has one (`/dev/watchdog0`), else
the BMC's (`crash-restart-watchdog.service` loads its driver); a host with neither is named by the deploy. In a node image the
setting is written and that unit is not, as the image does not know which of its
nodes needs it: a deploy to the running node installs it.

```bash
systemctl show -p RuntimeWatchdogUSec   # how long it waits; 0 is off
cat /sys/class/watchdog/watchdog0/state # active while systemd keeps it
```

## Settings

| Setting | Default | |
|---|---|---|
| `crash_restart_panic_seconds` | `10` | seconds from a panic to the reboot; `0` halts there for a person |
| `crash_restart_watchdog` | `5min` | how long the system may be silent; `"off"` for no watchdog |
