# Slurm NFS

Slurm cluster configuration for NFS filesystems

- [Slurm NFS](#slurm-nfs)
  - [Introduction](#introduction)
  - [Configuring NFS shares from the Slurm control node](#configuring-nfs-shares-from-the-slurm-control-node)
    - [Exports from the Slurm control node](#exports-from-the-slurm-control-node)
    - [NFS mounts on the clients](#nfs-mounts-on-the-clients)
  - [Mounting reliably at boot](#mounting-reliably-at-boot)
  - [Performance tuning for random I/O](#performance-tuning-for-random-io)
  - [Configuring a separate NFS server](#configuring-a-separate-nfs-server)
  - [Disabling NFS](#disabling-nfs)

## Introduction

Slurm clusters typically depend on the presence of one or more shared filesystems, mounted on all the nodes in the cluster.
Having a shared filesystem simplifies software installation and provides a common working space for user jobs,
and many common HPC applications depend on the presence of such a filesystem.

Our default configuration in DeepOps achieves this by configuring the Slurm control/login node as an NFS server,
and the compute nodes as clients of the NFS server.

## Configuring NFS shares from the Slurm control node

By default, we configure two NFS exports from the control node to the compute nodes:

- `/home`: The user home directory space is shared across all nodes in the cluster.
  This is a common pattern on most HPC clusters.
- `/sw`: This directory provides a separate directory for installing software that needs to be built from source.
  In most clusters this will be an admin-only area, not writeable by regular users, but this is a choice for the cluster admin.

If you would like to make changes to that configuration, you can do so be setting the following variables.

### Exports from the Slurm control node

```yaml
nfs_exports:
  - path: "<absolute path of exported directory on control node>"
    options: "<options for the NFS export>"        # e.g. rw,sync,root_squash,no_subtree_check
  - path: "<absolute path of another exported directory>"
    options: "<options for the NFS export>"
    clients: ["<host or network>"]                 # optional; default nfs_export_clients
```

You can add as many additional exports to the list as you wish, configuring each appropriately.

`options` holds the export flags alone, as in `/etc/exports` (`man 5 exports`). Every export is
offered to `nfs_export_clients`, which defaults to the cluster's networks (`cluster_networks`,
roles/network_defaults); an entry's own `clients` replaces it for that export.

The server publishes what it exports, and the filesystem each export lives on, as the
node_exporter metric `nfs_export_info{path,mountpoint}` (roles/textfile_keep, restored at every
boot). The alert `NfsExportFilling` warns when one of those filesystems is over 80% full for 30
minutes, once per filesystem: a nearly full filesystem slows every job reading from it.

### NFS mounts on the clients

```yaml
nfs_mount_options: "<nfs mount options>"
nfs_mounts:
  - mountpoint: "<absolute path of directory to mount share on clients>"
    server: "<hostname of NFS server>"
    path: "<path of the export from the server>"
  - mountpoint: "<absolute path of another directory to mount share on clients>"
    server: "<hostname of NFS server>"
    path: "<path of the export from the server>"
    options: "<nfs mount options for this mount only>"
    required: false  # a node may take jobs without it; true by default
```

As above, you can add as many additional mounts to the list as you wish. One list does for
the whole cluster: a host leaves out the entries whose `server` it is, so servers that
mount each other's exports need no list of their own. NHC keeps a node without one of its
mounts out of Slurm, but not for an entry with `required: false`: set it on a share a few
people use, so its server's restart does not take every node away.

`nfs_mount_options` is the single place to tune the client mount options: every entry
that does not set its own `options` is mounted with it, so a cluster tunes one string
instead of repeating it per mount. An entry that does set `options` overrides it
completely -- use that only for a mount that genuinely differs (a filer that needs a
smaller `rsize`, a share on a different fabric). For the available NFS options, see the
manpages for your Linux distribution: `man 5 nfs`.

## Mounting reliably at boot

A plain `/etc/fstab` entry is attempted exactly once, at boot. When a whole cluster
powers on together, a client regularly reaches `remote-fs.target` before its NFS server
is serving; the mount fails, `nofail` lets the boot continue, and nothing ever retries --
so the node comes up with `/home` missing and only `root` (whose home is local) can log
in. Boot ordering cannot fix this in general either: a head node serving `/home` and a
storage node serving `/scratch` mount each other, so neither of them can go first.

`x-systemd.automount` looks like the answer and is not, at least not for `/home`.
It makes `systemd-fstab-generator` create an `.automount` unit: the trigger is
established without contacting the server and the share is mounted on first access, so
boot order stops mattering. But a service with `ProtectHome=` cannot set up its mount
namespace over an autofs `/home`. It fails with

```
Failed to set up mount namespacing: /home: No such device
... Main process exited, code=exited, status=226/NAMESPACE
```

and `systemd-networkd`, `systemd-logind`, `polkit`, `systemd-timedated` and `chrony` all
set `ProtectHome=`. They fail together, systemd restarts them, and they fail again. The
node never finishes booting, because `e2scrub_reap.service` -- `ProtectHome=read-only`,
`Type=oneshot`, so no start timeout -- is pulled in by `multi-user.target` and blocks
there for good. A whole cluster went down this way.

So the default carries no `x-systemd.automount`. Set it per mount for a share nothing
sandboxes, never for `/home`. [Boot failures](../deepops/boot-failures.md) records what
this looks like on a console.

So the boot keeps the plain entries with `nofail` (a node that loses the race comes up
without the share rather than not at all) and the client retries what it lost:
`nfs_client_retry` (default true) installs `nfs-client-retry` and a timer that runs it
every minute from boot. For every NFS entry in the host's `/etc/fstab` that is not
mounted (`noauto` and automount entries aside), it asks the server whether it serves --
a TCP connect to port 2049 under a 5 s timeout -- and only then starts the entry's mount
unit, under `timeout`. It reads the mount tables with `findmnt`, never a `stat` (which
does not return on a hard mount whose server is gone), so no state of a server can wedge
it; each attempt is a journal line (`journalctl -u nfs-client-retry`: a mount at
notice, a share still missing at warning; a run with nothing missing writes nothing, not
even systemd's start and finish lines), and
`nfs_client_mount_missing` per entry goes to node_exporter, so `NfsMountMissing` warns when a
share stays missing for 15 minutes. Until it is mounted, NHC (which checks every
`nfs_mounts` entry but those with `required: false`) keeps the node out of Slurm, and returns it by itself afterwards.
`playbooks/utilities/nfs-mount.yml` runs the same script once, waiting up to
`nfs_mount_wait_timeout` for each server, on any host (it ships the script with the
`script` module). It reads fstab rather than `nfs_mounts`, so it mounts only what the
host was set up to mount.

Consequences worth knowing:

- **A shutdown must not depend on the servers.** A node holding a `hard` mount from a
  server rebooting alongside it blocks in uninterruptible sleep during its own shutdown
  and never reaches the reboot -- left powered on, off the network, and out of reach.
  `nfs_detach_on_shutdown` (default true) installs a unit that lazily detaches the mounts
  on the way down; a lazy detach sends no packets, so a server that has already gone
  cannot stall it. Only shutdown stops it (`RefuseManualStop=yes`): switching it off
  disables and removes it without detaching anything under running jobs.
  `playbooks/utilities/reboot.yml` does the same before it reboots, covering nodes that
  do not have the unit yet.
- **NHC walks into each mountpoint before reading `/proc/mounts`.** `nhc_check_mounts`
  emits a `check_file_test` ahead of `check_fs_mount_rw`. Harmless for an eager mount,
  and it keeps the check correct if a site does enable an automount elsewhere. See
  [Node Health Check](README.md#node-health-check).

## Performance tuning for random I/O

A single NFS server can become a **random-I/O bottleneck** under job load: it is one
network/metadata chokepoint, parity RAID (RAID5/6) pays a read-modify-write penalty on
small random writes, and hot job I/O run directly against the share competes with every
other node. No single knob fixes this -- separating hot I/O from NFS is the durable fix
-- but DeepOps ships sensible defaults and exposes the knobs below; **tune them for your
hardware in `config/group_vars/slurm-cluster.yml`** (site-specific values belong in
`config/`, never in the role defaults). In priority order:

1. **Keep hot I/O on node-local NVMe, not NFS.** Container import/unpack and dataset
   small-file reads are latency-bound random I/O that melts a single NFS head. The
   `enroot_*_path` defaults are already node-local -- **do not** repoint them at an NFS
   mount (see the warning in `config.example/group_vars/all.yml`). Stage datasets to
   the job's own local `/tmp` (`$TMPDIR`, removed with the job; ask for the space
   with `--tmp=SIZE` where `slurm_enable_job_scratch` gives it a filesystem of its
   own, docs/slurm-cluster/epilog-job-scoped-cleanup.md), compute locally, copy
   results back.

2. **Client mount options.** The default `nfs_mount_options` is
   `rw,hard,vers=4.2,nconnect=16,rsize=1048576,wsize=1048576,proto=tcp,timeo=600,retrans=2,_netdev,nofail`,
   with no atime option: nfs(5) says they have no effect on NFS mounts, and the access
   times the cleanups read are the server filesystem's (`relatime` there, never `noatime`).
   `vers=4.2` uses COMPOUND ops; `nconnect=16` opens 16 TCP connections per mount to beat
   the single-flow limit. **The default targets a 100GbE+ fabric** -- NetApp shows
   `nconnect` reaching ~line rate (~11 GB/s) on a single 100G NIC at 16 connections. On
   10 GbE one connection already fills the link with streams, and more of them still serve
   small random reads and small files faster (`docs/deepops/node-tuning.md`); max 16. Needs
   kernel >= 5.3, and keep it identical on every mount to the same server. Making small
   files gains nothing: those of one directory are committed one after another.
   (`man 5 nfs`)

3. **Server `nfsd` thread count.** The Linux default is only **8** threads -- far too few
   for many clients under random I/O (each thread serves one RPC and blocks on disk).
   `nfs_server_threads` defaults to **128** -- set it explicitly in `config/`
   (busy servers run 64-256; lower it on small servers, raise it if thread-starved). We do not
   auto-size to CPU count: very high counts (e.g. 192) can fail to start with ENOMEM
   on a busy, long-running server. Verify the live count with
   `cat /proc/fs/nfsd/threads` (root). The kernel offers no counter of starved threads:
   `sockets-enqueued` in `/proc/fs/nfsd/pool_stats` counts every enqueue in kernel 6.8
   (net/sunrpc/svc_xprt.c), not only the ones that found no thread as
   knfsd-stats.rst says, and the `th` line of `/proc/net/rpc/nfsd` is the thread count
   followed by a histogram that always reads zero (fs/nfsd/stats.c). Raise the count
   while clients see slow NFS calls and the server's disk is not busy
   (`roles/nfs/defaults/main.yml` says what else there is). (`rpc.nfsd(8)`)

4. **Server/client socket buffers.** DeepOps raises the TCP buffers for the NFS
   data path automatically (`nfs_tune_network: true` -> `/etc/sysctl.d/zz-deepops-nfs_common.conf`:
   `net.core.{r,w}mem_max=2147483647` (~2 GiB, the ESnet 100G ceiling), 1 GiB
   `tcp_{r,w}mem` autotune ceilings (ESnet's too), `netdev_max_backlog=300000` (ours, not ESnet's)). Set it false to
   opt out.

5. **Jumbo frames (MTU 9000) -- often a top win on high-bandwidth networks.** This is a
   network/NIC/switch setting (not a DeepOps var, since it lives in your netplan and
   switch config), but on a fast link it is frequently the single highest-ROI change: it
   cuts per-packet overhead and lets NFS approach line rate. Enable MTU 9000 on the
   storage NIC, every client NIC, AND the switch -- a mismatch causes fragmentation and
   makes things *worse*.

6. **Per-export options (set in `nfs_exports` `options`).** Keep `/home` (user data)
   `sync` for integrity. For a reproducible `/scratch` or `/data` export, use
   `async,no_wdelay` -- `async` is the single biggest throughput lever (a crash loses
   unflushed data, acceptable for scratch) and `no_wdelay` suits the small random writes
   of an NVMe backend. `no_subtree_check` is already the default. Example:
   `nfs_exports: [{path: /scratch, options: "rw,async,no_wdelay,no_root_squash"}]` (the
   flags alone: the clients come from `nfs_export_clients`).

7. **Storage and network topology (your hardware, configured outside DeepOps).**
   General principles to apply to whatever you run:
   - Parity RAID (RAID5/6) pays a read-modify-write penalty on small random writes;
     RAID10 (or ZFS mirror vdevs + a metadata special vdev) is far better for random I/O
     on a spinning-disk home.
   - Match expectations to your **network**: if the storage is faster than the link
     (e.g. an NVMe array on a 10/25GbE network), NFS is *network-bound* -- the array's
     value over NFS is then low latency + high IOPS, not raw bandwidth, so even a parity
     RAID is fine because the link caps throughput well below the array.
   - For bandwidth-bound jobs, stage to **node-local** NVMe (keep enroot/`TMPDIR` local).
     To exceed a single link, bond multiple NICs (LACP + `nconnect`) or move to a faster
     fabric; graduate to a parallel filesystem (BeeGFS/Lustre/WekaFS) only if GPUs are
     provably starved.

## A read cache on the node

A node can keep what it read over NFS on its own disk, so the next job, or the next epoch
of a job whose data is larger than its memory, reads it from there (FS-Cache, `roles/nfs_cache`;
[what it gains](../deepops/node-tuning.md#a-read-cache-on-the-node-fs-cache)). It is off by
default. Name the mounts in the `host_vars` of each host that is to have it:

```yaml
nfs_cache_mounts: [/home]
```

- **When it starts.** The mounts get the option `fsc`, which counts when a mount is made. A
  deploy never mounts `/home` anew under its users, so the cache is used from the host's next
  reboot on (or a drained remount).
- **Who keeps it right.** Nobody has to empty it, not even at the end of a job: the next
  job is who gains. The client asks the server as it does without a cache whether a file has
  changed, and reads a changed one anew. Writes go to the server at once.
- **How much room it takes.** It has no size of its own. It takes what is free on the
  filesystem of `nfs_cache_dir` until 15 % is left (`nfs_cache_free_percent`), drops what
  was used least from 17 % on until 20 % is free, and gives way as other files need the
  room. The jobs' `/tmp` ([job environment](job-environment.md)) is a file of its full size
  already, so neither takes from the other.
- **What it costs.** Everything the cache does not hold is written to the disk as it is
  read. Compare what a node reads from the servers in a day
  (`increase(node_mountstats_nfs_total_read_bytes_total[1d])`) with what its disk is made for (TBW),
  and watch the disk ([Disk health](../deepops/disk-health.md)). A consumer SSD on a node that reads 2 TB
  a day would be worn out in two years.
- **Whether it works.** `/proc/fs/fscache/stats` counts what was read from it and written to it
  (`IO: rd= wr=`). When the daemon ends, the kernel lets the cache go and reads from the
  server: nothing fails, and the alert of a failed unit names `deepops-nfs-cache.service`.

## Programs run on the server itself

A server of Linux 6.6 or newer lends a client that opens a file for reading and writing
a write delegation, and keeps the file open for writing itself until the client returns
it. A linker writes its output that way, so a program built on a client fails its first
start on the server with `Text file busy`, seconds or minutes later; that start recalls
the delegation and the next one works. Copied files and programs run on any client are
not affected.

Where people run programs on a server (a login node exporting `/home`, a compute node
exporting the scratch space), `nfs_server_delegations: false` in its `host_vars` grants
none (`fs.leases-enable`), applied at once by `playbooks/generic/nfs-server.yml`, which
restarts nothing. The price is an OPEN and a CLOSE to the server for each reopen of a
file: compare `events` (VFS opens) with the OPEN counts in a client's
`/proc/self/mountstats` for how many that is.

## NFS server auto-recovery

`nfs-server.service` is a `Type=oneshot` unit, so systemd ignores `Restart=` on it: a
failed *start* -- for example `rpc.nfsd` exiting with `ENOMEM` when a package upgrade
restarts the NFS stack -- otherwise leaves the server down until an operator intervenes.

DeepOps installs a small safety net (enabled by default) that turns a failed start into
a brief, self-healing event: an `OnFailure=` drop-in on `nfs-server.service` starts a
helper unit (`nfs-server-restart.service`) that waits, then retries
`systemctl restart nfs-server`. It is bounded, so a *persistent* failure still stops
(rather than flapping forever) for an operator to notice. `OnFailure=` fires on any
failure, so the helper first checks (`ExecCondition=`, `nfs_server_start_failed_check`)
that the failure was a start (`Result=exit-code`) and that no nfsd thread runs or is
stuck in uninterruptible sleep: a stop that hangs in the kernel, as on a server whose
nfsd deadlocked while stopping, is left alone, since restarting it only stacks more
stuck tasks. Tune or disable it in
`config/group_vars/slurm-cluster.yml`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `nfs_server_autorestart` | `true` | Enable the `OnFailure` auto-recovery. |
| `nfs_server_autorestart_retries` | `10` | Max retries before giving up (`StartLimitBurst`). |
| `nfs_server_autorestart_delay` | `30` | Seconds between retries (`ExecStartPre` sleep). |
| `nfs_server_autorestart_interval` | `600` | Rate-limit window in seconds; must exceed `retries * delay`. |

## Configuring a separate NFS server

If your site already has an NFS server, you may wish to use your existing server rather than setting up the Slurm control node to serve NFS.
To configure DeepOps to use your existing server, you should set the following configuration values:

- Set `slurm_enable_nfs_server` to `false`

- Put every host that mounts the shares in the `[slurm-nfs-client]` inventory group, e.g.
  as `[slurm-nfs-client:children]` listing `slurm-master` and `slurm-node`. Inventory
  groups decide which hosts each play runs on.

- Configure the `nfs_mounts` variable as shown below, repeating the list item for each NFS export

```yaml
nfs_mounts:
  - mountpoint: "<absolute path of directory to mount share on clients>"
    server: "<hostname of NFS server>"
    path: "<path of the export from the server>"
    options: "<nfs mount options>"
  - mountpoint: "<absolute path of another directory to mount share on clients>"
    server: "<hostname of NFS server>"
    path: "<path of the export from the server>"
    options: "<nfs mount options>"
```

## Disabling NFS

If you want to disable the use of any NFS mounts, or want to configure NFS yourself outside of DeepOps, set the following variables:

- Set `slurm_enable_nfs_server` to `false`
- Set `slurm_enable_nfs_client_nodes` to `false`

Both are components removed only explicitly (docs/deepops/component-state.md): turning a
switch off leaves what a host already has. To take an existing server or mounts away,
list `nfs` (the exports) or `nfs_client` (the mounts) in `deepops_component_removals`.
