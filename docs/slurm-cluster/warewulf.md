# Warewulf: stateless nodes booted from a node image

[Warewulf 4](https://warewulf.org/docs/) boots cluster nodes over the network from a node
image, each with the settings its entry in the node registry gives it. `roles/warewulf`
installs it on one Enterprise Linux head node, builds the registry from the inventory,
imports a node image from the Warewulf project's own images by digest, and serves the
nodes the Slurm client's settings (configless `slurmd`, MUNGE's key) in site overlays, as
the OpenHPC 4.2.1 guide sets up a Rocky Linux 10 cluster with Warewulf and Slurm. It is a
component, off by default (`slurm_enable_warewulf`). What it reads and why is in
[conformance/warewulf.yml](../../conformance/warewulf.yml).

| | |
|---|---|
| Release | Warewulf 4.7.3, the GitHub release RPM (the Enterprise Linux quickstart's preferred install) |
| Platforms | Rocky Linux 9 (ISC dhcpd and tftp-server) and Rocky Linux 10 (dnsmasq for both), as the RPM requires them ([platforms](../deepops/platforms.md)) |
| Not on | Ubuntu: Warewulf publishes no Ubuntu package; present stops there before it changes the host |
| Playbooks | `playbooks/provisioning/warewulf.yml` (the server), `playbooks/provisioning/warewulf-image.yml` (changing an image) |

## Setting it up

The server is one host of the cluster, usually the head node, in `[warewulf-server]`;
the nodes it boots are in `[warewulf-node]`:

```ini
[warewulf-server]
login

[warewulf-node]
gpu01 warewulf_hwaddr=02:00:00:00:00:01 warewulf_node_ipaddr=10.0.2.1
gpu02 warewulf_hwaddr=02:00:00:00:00:02 warewulf_node_ipaddr=10.0.2.2
```

`warewulf_hwaddr` is the MAC address of the interface the node boots from, and
`warewulf_node_ipaddr` its address on the provisioning network (default `ansible_host`;
`warewulf_ipaddr` is the server's, below), and `warewulf_node_netdev` the interface's name
where it differs from its node set's `warewulf_netdev`. The
role refuses a node without a MAC address and two nodes with the same address. In
`config/group_vars/slurm-cluster.yml`:

```yaml
slurm_enable_warewulf: true
warewulf_ipaddr: 10.0.0.1        # the server on the provisioning network
warewulf_netmask: 255.255.252.0
warewulf_netdev: eth0            # the nodes' boot interface, where it has a fixed name
warewulf_gateway: 10.0.0.1
warewulf_dns_servers: [10.0.0.1]
warewulf_fstab:                  # what every node mounts
  - {spec: "10.0.0.1:/home", file: /home, vfstype: nfs, mntops: "defaults,nofail"}
```

Warewulf writes each node's `/etc/fstab` at every boot from these entries (its `fstab`
overlay), so a line a role writes into the image never reaches a node. A node's own
mounts are its own entries: a node with `local_disk_devices` and a component that uses
them (job_scratch on a compute node, local_tmp on a login node) gets `warewulf_fstab`
and then that use's mounts (`local_disk_uses`, roles/local_disk), and a run on the
booted node makes the filesystem once (the component's playbook): Warewulf's own disk
provisioning through Ignition is a tech preview, and "The necessary file system may
alternatively be prepared out-of-band" (Provisioning disks).
[docs/deepops/local-disks.md](../deepops/local-disks.md) says what each use mounts.

Name each interface by the predictable name the kernel and udev give it (`eno1`,
`ibp65s0`; `udevadm test-builtin net_id /sys/class/net/<if>` prints it on a running
host), never `eth0`: Warewulf renames the interface with the node's MAC address to the
name given, and one of the kernel's own `eth` names may already be taken (Node Network).
Further networks, IPoIB or a second Ethernet, are `warewulf_network_devices`, each
with nodes.conf's fields: what every node shares in `group_vars`, each node's own
fields (its address, a device name its hardware gives otherwise) in its `host_vars`:

```yaml
warewulf_network_devices:        # group_vars
  ib: {type: infiniband, device: ibp65s0, netmask: 255.255.255.0}
```

```yaml
warewulf_network_devices:        # host_vars/gpu01.yml
  ib: {ipaddr: 10.0.3.1}
```

IPoIB needs `type: infiniband` for NetworkManager to configure it.

Then `ansible-playbook -l slurm-cluster playbooks/slurm-cluster.yml`, or the play alone:

```bash
ansible-playbook -K -l slurm-cluster playbooks/provisioning/warewulf.yml --check --diff
ansible-playbook -K -l slurm-cluster playbooks/provisioning/warewulf.yml
```

The server needs MUNGE's account (roles/slurm makes it on every Slurm host) and the
site's key (`slurm_munge_key_file`, docs/slurm-cluster/munge-key.md). Without Slurm on
the nodes, set `warewulf_slurm: false`.

### Login hosts: node sets

Hosts that need other software than the compute nodes, login hosts first, boot their
own image: put them in `[warewulf-node]` too and give them a node set. A host's set is
its `warewulf_node_set`, else `warewulf_profile`'s (`nodes`):

```yaml
warewulf_node_set: logins        # group_vars/slurm-login.yml
```

Each set is a profile of its name on top of `default`, and boots its own image,
imported from the same source: `nodes` the role's image (`rockylinux-9.9`), any other
set `<image>-<set>` (`rockylinux-9.9-logins`). The image play deploys each set's image
with the roles of its hosts' groups, so the login image gets `sackd`, the compute image
`slurmd`. Where a set's profile differs from the shared settings, `warewulf_node_sets`
replaces those fields for it (`netdev`, `netmask`, `gateway`, `dns_servers`,
`network_devices`, `extra`). A login whose default route leaves by a public interface:

```yaml
warewulf_node_sets:              # group_vars/slurm-cluster.yml
  logins: {gateway: ""}
warewulf_network_devices:        # host_vars/login01.yml: the shared IPoIB device's
  ib: {ipaddr: 10.0.3.101}       # address, and the public interface with the gateway
  public: {type: ethernet, device: eno1, ipaddr: 203.0.113.10, netmask: 255.255.255.0, gateway: 203.0.113.1}
```

### Large images: the two-stage boot

By default iPXE loads the whole image into memory before Linux starts (Warewulf's single
stage). Some firmware cannot hold an image of a few gigabytes: the node fetches the image
and the system overlay, then stops, with no error on the server, and `warewulfd` never sees
it ask for the runtime overlay (Warewulf's Known Issues, "Image Size Considerations"). A
node image with GPU drivers, CUDA and a parallel file system client is that large. Boot
such nodes in two stages: iPXE loads only the image's initramfs, and Linux fetches the
image.

```yaml
warewulf_ipxe_menu_entry: dracut   # every node set; or per set in warewulf_node_sets
```

The image play then installs the release's `warewulf-dracut` in each image and builds its
initramfs (`dracut --no-hostonly --add wwinit`), rebuilt whenever the kernel, its modules
or the module options change; the profile carries Warewulf's `IPXEMenuEntry` tag. Run the
image play, then the server play, then reboot the nodes. Back to `""`, the play removes the
package. In the initramfs each boot device asks DHCP for its address, which Warewulf's DHCP
gives the nodes it knows; `dracut_static` uses the inventory's addresses instead.

To power-cycle a node that hangs before its OS is up, use
`playbooks/utilities/power.yml -e hostlist=<node> -e bmc_power_action=cycle` (the node
drained first); it runs only on the machine running Ansible, through the node's BMC.

## What the role sets up

- **The package.** The release's el9 or el10 RPM, fetched and checked against the
  release's own sha256, installed with dnf, which brings in DHCP, TFTP, NFS and iPXE.
- **warewulf.conf.** The packaged file with the site's address and netmask, secure mode
  on (the runtime overlay goes only to root on a node), the `static` DHCP template (a
  lease for each node of the registry, no dynamic range) and Warewulf's own NFS server
  off: the cluster's NFS server is roles/nfs or the site's, mounted through
  `warewulf_fstab`. On Rocky Linux 10 it comments out `interface=lo` in
  `/etc/dnsmasq.conf`, as the dnsmasq page says.
- **nodes.conf.** The packaged `default` profile, a `nodes` profile (`warewulf_profile`)
  as OpenHPC's, and every node of `[warewulf-node]`. `wwctl node set` and `wwctl profile
  set` change the same file: the next run writes the inventory's back. Further profile
  fields go in `warewulf_profile_settings`.
- **Site overlays.** `deepops-nodeconfig` (system): drop-ins that start sshd, its key
  generation and munge after wwclient. slurmd's options (configless `--conf-server`, the
  PMIx settings containers need) are the image's, written by `roles/slurm` as on any
  host, never an overlay's (OpenHPC's `slurmd.ww` replaced that file at boot). `deepops-secrets` (runtime): MUNGE's key, munge's
  own, 0400, and the site's further root-only files (`warewulf_runtime_files`, each
  `{src, dest, mode}`, 0600 by default, in directories root's alone; one dropped from
  the list goes), for secrets that must never be in an image. The profile moves the SSH
  host keys to the runtime overlay too. `ssh.host_keys`, a site overlay of the
  distribution's name: the nodes' host keys as the images' own OpenSSH wants them, so
  sshd takes them and `ssh-keysign` can sign a host-based login. On Rocky Linux 9 that is
  each private key `root:ssh_keys`, 0640; on 10, which has no such group, root's alone,
  0600 (its sshd refuses a key a group reads). The images decide, whatever release the
  server is: the private keys' group is the number of the group `ssh-keysign` has in them.
  Where that is `ssh_keys`, every image and the server, if it has the group, must agree
  on the number, or the play stops and says what to do.
- **The host overlay** (rendered onto the server by every `wwctl configure`): a clone
  without `/etc/hosts.ww` (roles/deepops_hosts writes `/etc/hosts`) and without
  `ssh_setup.sh` and `.csh`, Warewulf 3's login scripts that gave everyone who logged in
  to the server a key without a passphrase and `StrictHostKeyChecking=no` for every host;
  copies an earlier configure rendered go too ([Accounts](../deepops/accounts.md),
  Logging in between hosts, and what they left in homes).
- **Accounts.** `wwctl image syncuser` writes an image's passwd and group as the server's
  files plus the names only the image has, but only at import or build, and Warewulf's
  `syncuser` overlay puts the image's lines first: a later change on the server (someone
  taken out of a group, a shell set to nologin) never reached a booted node. The runtime
  overlay holds templates that merge as syncuser does, the server's files first
  (`warewulf_accounts_from_server`, on by default), and the nodes fetch it again while
  they run. A group several service accounts share (`system_groups`) keeps the members of
  both, as an account only the image has is in no line of the server's; every other
  group's members are the server's alone. `warewulf_syncuser_shadow: true` adds shadow and gshadow, root's alone, for
  password logins and an administrator's sudo password where no directory holds them.
  A path unit on the server (`warewulf-accounts.path`, `warewulf_syncuser_rebuild`)
  builds the overlays again when one of the four files, root's keys or `/etc/hosts`
  changes, which Warewulf's own autobuild does not detect. Where the image's nodes read the directory
  (`directory_service: ldap`), the image keeps no entry in the people range
  (`people_uid_min` to `people_uid_max`): what it had there were syncuser's copies of the
  server's accounts, which the merge would give back to the nodes after the server's
  own were retired ([accounts.md](../deepops/accounts.md#moving-to-ldap)). The nodes then
  have the server's local accounts and the directory's people. SSSD's password for the
  directory's read-only account, a file of its own in the image
  (`directory_sssd_reader_file`), moves to the runtime overlay when the image is built,
  with the image's owner and mode; sssd on the nodes waits for wwclient.
- **File capabilities.** The image a node boots is a cpio archive, which keeps no
  extended attributes, so a file's capabilities are lost at boot (Warewulf issue 730):
  enroot's `enroot-aufs2ovlfs` without `cap_sys_admin` fails every unprivileged import.
  The image play records them (`getfattr --dump`, `/etc/deepops/file-capabilities` in
  the image) when it closes the image, and a prescript in the system overlay restores
  them before init (`/warewulf/init.d/80-deepops-file-capabilities`), as Warewulf's
  maintainers describe; its line is in the node's boot console log.
- **Documentation.** The project's images install packages without it
  (`tsflags=nodocs`), so a node had no manual page. The image play takes that line out of
  the image's `dnf.conf` and installs what its packages lack
  (`warewulf_image_documentation`).
- **The node image.** `ghcr.io/warewulf/warewulf-rockylinux` of the server's release,
  by digest (`warewulf_images`, `warewulf_node_platform`), imported under the name
  `rockylinux-<tag>`, given the server's accounts and their numbers (`wwctl image
  syncuser`, after moving the names only the image has off the server's numbers) and
  built. A file whose owner is renumbered loses its setuid and setgid bits, which the role
  puts back as the image's rpm records them. An imported image is never imported again:
  a new pin is a new name, and the site's changes stay in the old one until it moves
  them.
- **Services.** warewulfd enabled and running; after a change to warewulf.conf,
  nodes.conf or the overlays, `wwctl configure` of TFTP, DHCP, NFS (when on) and SSH,
  a restart of warewulfd and `wwctl overlay build`. Where firewalld is installed, its
  warewulf, dhcp and tftp services. With roles/ingress_policy, the provisioning network
  must be one of `cluster_networks`.
- **/etc/hosts.** `wwctl configure --all` would render Warewulf's host overlay's
  `/etc/hosts.ww` into `/etc/hosts`, which roles/deepops_hosts writes. The role keeps a
  site copy of the host overlay without that file (`wwctl overlay delete host
  /etc/hosts.ww`, cloned again for a new release), runs the configure steps one by one
  without `hostfile`, and lists the nodes and the `warewulf` name in a hosts-file
  fragment instead. The nodes get the server's file whole, through the hosts overlay, at
  boot and when it changes; `playbooks/generic/hosts.yml` writes it on the server and on
  no node Warewulf boots.

The image itself needs what the overlays expect: slurmd and munge installed and enabled,
munge's own key removed (OpenHPC 4.2.1 section 5.4). The image play below does it.

## Changing an image

An imported image is a directory on the server (`/var/lib/warewulf/chroots/<name>/rootfs`)
that `wwctl image shell` and `wwctl image exec` enter: they mount `/dev`, `/sys`, `/proc`,
`/run` and the server's `resolv.conf` in it, run the command, run the image's
`/etc/warewulf/image_exit.sh` and build the image. `playbooks/provisioning/warewulf-image.yml`
does the same with the cluster's own deploy in place of the command: it mounts what exec
mounts (`warewulf_image_mounts`), reaches the image through Ansible's chroot connection
(`community.general.chroot`), runs `playbooks/slurm-cluster.yml` on it, then runs the exit
script, unmounts and runs `wwctl image build`. The chroot connection runs on the
controller, so the playbook runs on the Warewulf server, as root, from a checkout of the
user who deploys; so the run must leave nothing of root's in it. `uv run --no-sync` keeps
uv from writing the environment (run `uv sync` as yourself first when `uv.lock` moved),
and `PYTHONDONTWRITEBYTECODE=1` keeps Python's bytecode cache out of the checkout:
without it, root's `__pycache__` beside the plugins was left there, which the user could
then neither update nor remove. Each node set's image
is a host the play adds, in the groups of the nodes that boot it (so the cluster's
settings reach it as they reach a node), and in the group `warewulf-image`, which a limit
must name too; the deploy runs in every set's image at once.

The kernel in the image is the server's, so what runs there must not change it. The
chroot connection enters through `roles/warewulf/files/image-chroot`, without the
capabilities to change the server's firewall, network, modules or clock, and `/proc/sys`
is mounted read-only:

```bash
sudo env "PATH=$PATH" PYTHONDONTWRITEBYTECODE=1 uv run --no-sync ansible-playbook playbooks/provisioning/warewulf-image.yml -l warewulf-server,warewulf-node,warewulf-image
```

An image's hardware is its nodes': in the chroot `/sys` is the server's. So the first
play reads each node's own over SSH (`roles/facts`, which changes nothing on a node but
the fact scripts every deployed host has), and the image gets what any of them has (GPUs,
a BMC, an InfiniBand adapter), so a component one of them needs is in it, while a role
that writes each host's own values writes one set per node (the health checks,
`roles/nhc`). A node the play cannot reach is left out and named: run the playbook again
once it is up. So is a node whose facts lack one of those (facts cached from before it
existed): what it has is unknown, never none, and with no node read the build stops.

`--tags` deploys only the components it names into the image again; the plays that read
the nodes, open the image and build it run whatever the tags, and the rest of the image
stays as the last full run left it (its root holds it between runs):

```bash
sudo env "PATH=$PATH" PYTHONDONTWRITEBYTECODE=1 uv run --no-sync ansible-playbook playbooks/provisioning/warewulf-image.yml -l warewulf-server,warewulf-node,warewulf-image --tags rdma-core
```

The deploy gives the image what it gives its nodes, component by component (the
component map, [Component state](../deepops/component-state.md)); a component only an image
has names the group `warewulf-image` (the IBM Storage Scale client, whose nodes join at
boot: [IBM Storage Scale client](./storage-scale-client.md)), and a site sets what differs
in its image in `config/group_vars/warewulf-image.yml`. Every play of the deploy honours
`hostlist`, which the image play sets to the image alone, so the deploy runs on neither
the server nor the nodes. Each role does in an image what a node needs at boot: it installs and
writes, against the image's own facts (its distribution, release and kernel), with the
mounts its nodes have (their root in memory and `warewulf_fstab`), and leaves services,
kernel settings and the running host's state to the boot. The image records what it was
deployed from, as a host does, so its nodes report it. A run that fails while the deploy
runs leaves the image mounted and not built: run it again.

A deploy to the running nodes still converges them, until their next boot: the image is
what they boot. A node that reboots, after a power cut as after a drain, goes back to what
its image holds, so an image older than the checkouts is behind like a host. The image's
component record holds what each node that boots it would record (one digest, or one for each
node where their settings differ), the server publishes it (`warewulf-image-metrics`:
`warewulf_image_component_source_info`), and `NodeImageBehind` and `deploy.py` name the
images behind (`deepops:image_component_behind:info`). A deploy never builds one by itself,
since the next node to reboot boots the new build, a new kernel or driver in it too:

```bash
uv run scripts/deepops/deploy.py --images   # on the Warewulf server, as yourself
```

builds those that are behind, with the command above. Where the site holds Slurm back
(`deepops_deploy_holds`) the image keeps its Slurm and still gets the job scripts and node
access ([Holding Slurm back](slurm-upgrade.md#holding-slurm-back)); a node down when only a
live deploy brought them would lose them at its next boot. A node that booted a build with a
record is behind on exactly what changed since, and `deploy.py` brings that alone.

A node booted before its image was built again runs the earlier build until it reboots.
The server publishes which image each node boots and each such image's packages as one
fingerprint (`warewulf-image-metrics`, hourly and after every image build:
`warewulf_node_image_info`, `warewulf_image_packages_info`), taken as every host takes its
own (`os-updates-metrics --digest`, `os_updates_packages_digest_info`). A node whose
fingerprint is not its image's is behind it (`deepops:node_image_behind:info`): the
`NodeImageNotBooted` notice names it, and the alerts that compare hosts
(`OsPackageVersionsDiffer`, `OsKernelsDiffer`, `ComponentVersionsDiffer`) leave it out, its
versions being the earlier build's. Reboot it when its jobs allow, or at the maintenance
window; a package changed on a node by hand shows the same way and goes at the same boot.

What an image lacks, all its nodes lack, so the server measures it once for each image
(`warewulf-image-updates`, daily and after every image build) and no node asks a repository:
`warewulf_image_updates_pending_packages{image, kind}` (kind `all` or `security`), each
package by name, and since when. The image's own dnf answers, on an overlay in memory over
the image's root, so nothing is written into the image. `NodeImageSecurityUpdatesPending`
names an image that has lacked a security update for over 14 days. A build takes the security
fixes but the stacks held back (`os_updates_held_back`: the kernel, the driver, Slurm); to
take those too, add `-e '{"os_updates_held_back": {}}'` to the build's command above. When to
build stays yours to choose: each node takes the new image at its next reboot.

## Migrating from Warewulf 3

Warewulf publishes no guide from Warewulf 3 to 4; what follows is derived from the two
releases' own packaging and documents, and says where each step comes from.

- **The packages exclude each other.** The release's spec declares `Conflicts: warewulf < 4`
  and conflicts with `warewulf-common`, `warewulf-cluster`, `warewulf-vnfs`,
  `warewulf-provision` and `warewulf-ipmi`, the Warewulf 3 packages: dnf refuses the
  install while any is there. Remove them (and Warewulf 3's httpd provisioning
  configuration) before the play runs, with `dnf remove --noautoremove` and the
  packages' names (OpenHPC's `warewulf-*-ohpc`), after `--assumeno` shows what goes:
  without it dnf also removes what they pulled in that nothing else depends on
  (`clean_requirements_on_remove`, on by default), which can be a service's database
  (MariaDB, installed with Warewulf 3's local database and used by slurmdbd since),
  the DHCP or TFTP server Warewulf 4 needs again, or httpd.
- **The node database does not carry over.** Warewulf 3 keeps nodes in a MySQL or
  MariaDB database edited with `wwsh` (its `database.conf`); Warewulf 4 reads only
  `nodes.conf`, and `wwctl upgrade nodes` upgrades a 4.x file, not a 3.x database. Take
  each node's name, boot interface MAC address and address from `wwsh node print` into
  the inventory (`[warewulf-node]`, `warewulf_hwaddr`, `warewulf_node_ipaddr`); the role
  writes `nodes.conf` from it.
- **VNFS images and bootstraps do not carry over as they are.** Warewulf 3 boots a VNFS
  built from a chroot (`wwvnfs`) with a separate bootstrap kernel (`wwbootstrap`);
  Warewulf 4 boots an image that holds its own kernel and init (Images). A Warewulf 3
  chroot directory can be imported (`wwctl image import <dir> <name>`, Images, local
  directories), but it was never built to boot under Warewulf 4: start from the
  project's image the role imports and apply the site's changes with the image play.
- **Distributed files become overlays.** Warewulf 3's `wwsh file` objects (passwd and
  group, the MUNGE key, slurm.conf) map to the `syncuser` runtime overlay and the
  account templates for accounts (shadow too, as `wwsh file` copied it, with
  `warewulf_syncuser_shadow`),
  `deepops-secrets` for MUNGE's key, and configless Slurm in place of a copied
  slurm.conf.
- **One DHCP server on the network.** Both releases answer DHCP and TFTP on the
  provisioning network, so the change is a window: stop Warewulf 3's services, run the
  play, then reboot the nodes. Warewulf 4's `wwctl configure dhcp` writes the DHCP
  server's configuration over Warewulf 3's.

## Removing it

Removal is explicit (the nodes boot from it): name `warewulf` in
`deepops_component_removals`. absent removes the package, warewulf.conf, nodes.conf, the
role's site overlays, the overlay images Warewulf built of them (they hold MUNGE's key and
the nodes' SSH host keys) and its hosts-file lines, and gives dnsmasq its `interface=lo`
back. The node images and the keys under `/etc/warewulf/keys` are data and stay.

## Upstream direction

Warewulf's development documents (after 4.7) give each service of the host overlay a
name of its own in `warewulf.conf` (`wwctl upgrade config`), which would let a site turn
off the `/etc/hosts` rendering instead of keeping a copy of the host overlay. The 4.7
releases have no such setting.
