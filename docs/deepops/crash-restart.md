# A host that starts again by itself

What brings a host back after each way it can stop, and what does it:

| What happened | What starts it again |
|---|---|
| The power came back after a cut | The BMC's power restore policy (`bmc_power_restore_policy`, [BMC](bmc.md)), then every service by its unit |
| The kernel panicked | The kernel itself, `crash_restart_panic_seconds` later (10); where kdump is on, after the crash dump |
| The system froze: nothing runs, nothing answers | The hardware watchdog, once the system manager was not heard for `crash_restart_watchdog` (5 minutes) |
| A Slurm node answers Slurm on no way it is asked, nor a ping, nor any connection | The controller, through the node's BMC ([`node_recovery`](../slurm-cluster/README.md)) |
| A service failed | systemd, by the unit's own `Restart=` |

`roles/crash_restart` (`playbooks/generic/crash-restart.yml`, part of every deploy) sets the
second and the third on every host. It takes effect at once, without a reboot.

## The watchdog

A hardware watchdog is a timer that resets the machine when it runs out. systemd writes
to it at least twice per `crash_restart_watchdog`, so it runs out only when the system
manager itself no longer runs: a load, a slow disk or a full memory does not stop it for
minutes. The role uses the chipset's watchdog where the host has one (`/dev/watchdog0`), else
the BMC's (`crash-restart-watchdog.service` loads its driver); a host with neither is named
by the deploy. A node image has the setting and that unit, whatever its nodes have: at each
boot the unit loads the driver where there is a BMC (`/dev/ipmi0`, which `roles/bmc` or the
IPMI exporter has the kernel make) and no chipset watchdog.

```bash
systemctl show -p RuntimeWatchdogUSec -p WatchdogLastPingTimestamp   # how long it waits (0 is off), and the last write
sudo ipmitool mc watchdog get                                        # the BMC's own word, where it is the BMC's
```

The BMC's driver makes `/dev/watchdog` alone, never `/dev/watchdog0` or an entry under
`/sys/class/watchdog`: ask systemd, not those.

## Settings

| Setting | Default | |
|---|---|---|
| `crash_restart_panic_seconds` | `10` | seconds from a panic to the reboot; `0` halts there for a person |
| `crash_restart_watchdog` | `5min` | how long the system may be silent; `"off"` for no watchdog |
