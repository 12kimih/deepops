# A host that starts again by itself

What brings a host back after each way it can stop, and what does it:

| What happened | What starts it again |
|---|---|
| The power came back after a cut | The BMC's power restore policy (`bmc_power_restore_policy`, [BMC](bmc.md)), then every service by its unit |
| The kernel panicked | The kernel itself, `crash_restart_panic_seconds` later (10); where kdump is on, after the crash dump |
| The system froze: nothing runs, nothing answers | The hardware watchdog, once the system manager was not heard for `crash_restart_watchdog` (5 minutes) |
| A Slurm node answers Slurm on no way it is asked, nor a ping, nor any connection | The controller, through the node's BMC ([`node_recovery`](../slurm-cluster/README.md)) |
| The power cut damaged a filesystem | The check at boot, which repairs it (`crash_restart_fsck_repair`) and goes on; see below |
| A service failed | systemd, by the unit's own `Restart=` |

`roles/crash_restart` (`playbooks/generic/crash-restart.yml`, part of every deploy) sets the
panic's, the watchdog's and the check's on every host. The first two take effect at once, the
check's argument at the next boot.

## After a power cut

A filesystem whose journal is whole is back in seconds or, on a very large one, minutes. One
found damaged is checked in full before the system goes on, and that takes as long as its
files need: 1 hour 27 minutes for 204 TiB of 200 million files on hard disks. The console
shows `A start job is running for File System Check`, with the time so far. **Leave it
running**: a restart (Ctrl-Alt-Del) begins the same check from the start.

- systemd's default repairs only what is safe without a question and stops the boot in
  emergency mode at anything else, without network, until a person answers at the console.
  `fsck.repair=yes` repairs that as well; what lost its name is in the filesystem's
  `lost+found`.
- A power cut should not damage a journaled filesystem at all. It does where a disk
  acknowledged writes it still held in a volatile cache: turn the drives' own caches off
  behind a RAID controller ([RAID](raid.md), `disk_cache`; the alert
  `RaidDriveCacheUnprotected` finds them), or use disks with power-loss protection.
- Quotas kept in files (`usrjquota=`) are counted again after a repair, 14 minutes on that
  filesystem, read-only meanwhile. The ext4 quota feature needs no count
  ([disk quota](disk-quota.md)).
- The switch is a part of the host's way back: servers up before it are up without a
  network. Put its power supplies, and each server's, on two circuits.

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
| `crash_restart_fsck_repair` | `"yes"` | what a check at boot does with damage: `"yes"` repairs it, `preen` only what is safe unasked, `"no"` nothing |
