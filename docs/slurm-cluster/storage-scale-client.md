# IBM Storage Scale client

`roles/storage_scale_client` installs the IBM Storage Scale (GPFS) client so hosts and
stateless nodes mount the file systems of a site's existing Storage Scale cluster. It
installs and builds software only: it never administers the cluster (no `mmaddnode`,
`mmchconfig`, `mmchlicense` or `mmdelnode`). Adding each node to the cluster and
designating its license stays with the storage administrator.

The role runs in two places:

- **A stateful host** (`[storage-scale-client]`, `slurm_enable_storage_scale_client`,
  `playbooks/generic/storage-scale-client.yml`). The role installs the client, builds the
  portability layer for the running kernel. The host keeps its own `/var/mmfs`. Where
  `storage_scale_client_join_mounts` names file systems, the join unit starts GPFS at
  boot and waits for them, as on a node.
- **A Warewulf node image** (`slurm_enable_storage_scale_client`, the group
  `warewulf-image`, [Changing an image](./warewulf.md#changing-an-image)). The role installs the client in
  the image, builds the portability layer for the image's kernel, and turns on a unit that
  joins the cluster at every boot.

It is written for Rocky Linux 9 and 10 and pending on Ubuntu. IBM Storage Scale 5.2.3
lists no RHEL 10 kernel, so on Rocky Linux 10 the role refuses the kernel until a release
lists one. The record of what IBM's documents require, and how the role meets each, is
`conformance/storage_scale_client.yml`.

## The packages

IBM Storage Scale is licensed: the role never downloads it. The site supplies the
release's RPM files in a directory on the controller (`storage_scale_client_source`):
the files an IBM self-extracting package or a storage vendor's bundle unpacks. The role
needs these files, named `NAME-VERSION-RELEASE.ARCH.rpm`:

- `gpfs.base`, `gpfs.gpl`, `gpfs.msg.en_US`, `gpfs.compression` at
  `storage_scale_client_version` (for example `5.2.3-6.5`, which is 5.2.3 PTF 6, efix 5);
- `gpfs.gskit` at `storage_scale_client_gskit_version`;
- the edition's license package, `storage_scale_client_license_package` (`gpfs.license.da`
  for Data Access).

Nothing installs unverified. Give one of:

- `storage_scale_client_gpg_key`: IBM's `SpectrumScale_public_key.pgp` from the
  installation images. Each file must carry a good signature from it, checked in a
  keyring of the role's own, so the host's rpm database keeps no key.
- `storage_scale_client_checksums`: `{file name: "sha256:<hex>"}` for every file, taken
  from a source the site verified (a vendor bundle's signed checksums). Use this for a
  bundle that ships no IBM key.

The role refuses to run with neither, without the source, with a missing file, or with a
file whose digest differs.

## The portability layer

The kernel modules (`mmfs26.ko`, `mmfslinux.ko`, `tracedev.ko`) are built from
`gpfs.gpl`'s source as IBM's README describes (`configure`, `make World`, `make rpm`). The
build runs on a copy of the source in a staging directory that is removed afterwards. The
result is installed as the `gpfs.gplbin-<kernel>` package, so rpm owns the modules and
`absent` removes them. The build needs `kernel-devel` of the target kernel, `gcc`,
`gcc-c++`, `cpp`, `binutils`, `elfutils-libelf-devel`, `make`, `rpm-build` and
`kernel-headers`, all from the host's (or the image's) own repositories. The
`kernel-devel` of an older minor release is in the Rocky Linux vault: add it as a
repository in the image when the image keeps such a kernel.

The target kernel:

- on a host, the running kernel;
- in an image, the newest kernel installed in it, which is the one Warewulf boots. The
  build server's `uname -r` is never used. Set `storage_scale_client_kernel` when the
  nodes boot another kernel (`wwctl node set --kernelversion`).

Before anything changes, the target kernel must belong to a release IBM tested
(`storage_scale_client_tested_kernels`, from the FAQ's table for the PTF, x86_64). A
kernel of the same release stream and minor release is accepted, since IBM says "Kernel
errata can be applied". Any other kernel is refused. When moving to a new PTF, read its
table again.

IBM's own build refuses a kernel newer than the running one, or of another RHEL minor
release, except in its containerized-build mode. An image's kernel is that case, so the
role uses that mode whenever the target is not the running kernel. The record lists this
as a deviation.

## Inside an image

The image is a chroot on the Warewulf server, and its `/proc` is the server's. On a
removal or an upgrade, IBM's package scripts unmount GPFS file systems, stop `mmfsd` and
unload its modules unless `/proc/cmdline` is missing, which they read as "installed in an
alternate root directory". If the Warewulf server itself runs GPFS, a plain `dnf` in the
image would shut it down. The role runs every IBM package transaction in the image in a
mount namespace of its own, with an empty `/proc` and `MM_INSTALL_ONLY`/`GPFS_BG` set, so
the scripts never reach the server.

## Joining the cluster at boot

A stateless node's `/var/mmfs` is empty at every boot. `storage-scale-join.service` runs
before `mmautoload` and before `storage_scale_client_join_before`, after the network and
wwclient. By default those are `slurmd` and `systemd-user-sessions`, the unit that lets
users log in: until it runs, only root can. In order, it:

1. waits until the node's admin node name is one of its own addresses
   (`storage_scale_client_join_node_name`, a printf pattern of the short host name:
   `%s-ib` for nodes named after their InfiniBand interface), because `mmsdrrestore`
   finds the node by its local addresses;
2. restores the configuration with `mmsdrrestore`;
3. makes each of `storage_scale_client_join_mounts` immutable (`chattr +i`) while nothing
   is mounted there, so nothing can be written under the mount;
4. starts GPFS with `mmstartup`;
5. waits for each of `storage_scale_client_join_mounts`, so units ordered after it find
   the file systems. The file systems mount as the cluster says (their automount
   setting).

If GPFS does not come up, the unit gives up after `storage_scale_client_join_timeout` and
users are let in without the file systems, so an administrator can still reach the host.

The configuration comes from one of two places:

- **The runtime overlay (preferred).** Copy the cluster's `/var/mmfs/gen/mmsdrfs` and its
  key files (`/var/mmfs/ssl/stage/genkeyData<N>`) from a node of the cluster to the
  controller. Hand them to the nodes through Warewulf's runtime overlay, which only root
  on a node receives:

  ```yaml
  warewulf_runtime_files:
    - {src: "{{ inventory_dir }}/files/storage-scale/mmsdrfs", dest: /etc/storage-scale/join/mmsdrfs}
    - {src: "{{ inventory_dir }}/files/storage-scale/genkeyData1", dest: /etc/storage-scale/join/genkeyData1}
  ```

  Where the Warewulf server is itself a node of the cluster, hand the nodes its own
  files instead, read on the server as root (`remote_src: true`): they are the current
  ones at every run, and no copy of them exists anywhere else.

  ```yaml
  warewulf_runtime_files:
    - {src: /var/mmfs/gen/mmsdrfs, remote_src: true, dest: /etc/storage-scale/join/mmsdrfs}
    - {src: /var/mmfs/ssl/stage/genkeyData1, remote_src: true, dest: /etc/storage-scale/join/genkeyData1}
  ```

  The unit places the key files where `mmsdrrestore` looks for them and runs
  `mmsdrrestore -F`. No remote shell and no root SSH key are needed. The node then
  refreshes the configuration from the cluster's CCR servers. Copy the files again when
  the cluster's keys change (`mmauth genkey`); with `remote_src`, rerun the play.
- **A configuration server** (`storage_scale_client_join_server`). The unit runs
  `mmsdrrestore -p <server> -R scp`, which needs root's SSH key on the node and the
  node's key authorized on the server. That key must never be in the image: deliver it
  through `warewulf_runtime_files` too (`dest: /root/.ssh/id_ed25519`).

The key files and `mmsdrfs` are the cluster's secrets: never put them in an image or in
the repository.

## Filesets

A tree the site keeps on the file systems for every host, such as the shared software
(`sm_prefix`, `/sw`) or OpenHPC's `/opt/ohpc/pub`, belongs in an independent fileset of
its own: an inode space with its own limit, a fileset quota, and snapshots of that tree
alone, taken before a change to it and restored in minutes. `storage_scale_filesets`
declares them and `playbooks/generic/storage-scale-filesets.yml` keeps them, from the one
node of `storage_scale_filesets_host` that may run IBM's administration commands (root,
and remote shell to every other node of the storage cluster):

```yaml
storage_scale_filesets_host: head-node
storage_scale_filesets:
  - {name: sw, filesystem: fs1, path: /gpfs/fs1/sw, inode_limit: 10000000, block_quota: "1T:1T",
     comment: shared software}
```

A missing fileset is created (`mmcrfileset --inode-space new --inode-limit`), linked at its
junction (`mmlinkfileset -J`, refused while anything is at the path), its inode limit
raised (`mmchfileset`, never lowered) and its quota set (`mmsetquota`) where it differs.
A fileset is never moved, unlinked or deleted by a run: that, and its files, stay the
storage administrator's. IBM enforces no quota on root by default
(`enforceFilesetQuotaOnRoot`): a tree only root writes is counted against its quota and
reported, not stopped.

Each host then mounts the trees where software expects them, from
`storage_scale_client_binds`: a bind mount per path, as a mount unit of its own in the
image as on a host, after the join unit (whose `storage_scale_client_join_mounts` must hold
each source) and before Slurm and user logins. The join unit starts them once the file
systems are mounted: a bind needs the mount its source is in, and started by a target,
systemd would try that mount before GPFS runs, from the line GPFS keeps in the `fstab` of
a host with a disk, and give up on both. Without the join unit, `remote-fs.target` wants
them. Each is a network mount (`_netdev`): a local one is ordered early in boot, before
the network the file systems need, and systemd would find an ordering cycle:

```yaml
storage_scale_client_binds:
  - {path: "{{ sm_prefix }}", source: /gpfs/fs1/sw}
  - {path: /opt/ohpc/pub, source: /gpfs/fs1/sw/ohpc/pub}
```

A bind, not a symbolic link: `ohpc-filesystem` owns `/opt/ohpc/pub`, and rpm updates a
directory it owns only while it is one; programs also record the path they ran from.
Moving a tree there is a copy while nothing writes it (`rsync -aHAX` into the fileset),
then the binds, then the old copy removed once every host mounts the new one.

Where a server shares the tree over NFS, its clients go first. A bind on the server over
a path it exports hides the tree the export's file handles name, and every client still
mounting it waits on them for ever, its processes stuck in D state and its logins with
them. So: the clients bind the tree themselves (a host deploy, or a node image and a
reboot), the server's export goes (`exportfs -u`, its exports file), and only then the
server binds. The role refuses a bind over a path the host exports (the kernel's
`/var/lib/nfs/etab`, whatever wrote it).

## Removing it

`storage_scale_client_state: absent` (or `deepops_component_removals:
[storage_scale_client]` for a stateful host; the component has `removal: explicit`)
removes the packages, the portability layer, the build packages the role installed, and
the join unit. It refuses on a host where `mmfsd` runs or its kernel extensions are
loaded: drain the node and run `mmshutdown` on it first. `/var/mmfs`, the node's cluster configuration, stays. Removing
the node from the cluster is the storage administrator's job.

## Tests

`roles/storage_scale_client/molecule/default` covers, on Rocky Linux 9 and 10, every
refusal, the join unit and its program against stand-ins for IBM's commands, and
`absent`. The release's packages are in no repository. To run the full install, set
`STORAGE_SCALE_CLIENT_RPMS` to a directory on the Docker host holding them and a
`SHA256SUMS` beside them. The scenario then installs the client into the container as
into an image and builds the layer for a Rocky Linux 9.7 kernel from the vault, which is
not the running one.
