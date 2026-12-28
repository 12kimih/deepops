# Package mirror: dated snapshots on shared storage

A host installs whatever version its repositories hold when it installs, so hosts set up
or updated on different days drift apart, and every host fetches every package over the
site's own Internet line. `roles/package_mirror` keeps dated snapshots of the upstream
repositories a site names on storage its hosts mount: one host of `[package-mirror]`
fetches them on a timer, in the quiet hours and at a capped rate, and publishes the day's
snapshot beside the earlier ones. It is a component, off by default (`package_mirror_root`).

| | |
|---|---|
| Tool | `dnf reposync` (dnf-plugins-core), through `package-mirror` (`cluster_tools.package_mirror`) |
| Platforms | Rocky Linux 9 and 10; no Ubuntu host reads a dnf repository ([platforms](platforms.md)) |
| Playbook | `playbooks/generic/package-mirror.yml` |

## Setting it up

```ini
[package-mirror]
login
```

```yaml
# config/group_vars/all.yml
package_mirror_root: /sw/repos
package_mirror_repos:
  - name: epel-9
    url: https://dl.fedoraproject.org/pub/epel/9/Everything/x86_64/
    gpgkey: https://dl.fedoraproject.org/pub/epel/RPM-GPG-KEY-EPEL-9
package_mirror_schedule: "*-*-* 02:30:00"
package_mirror_throttle: 8M
```

The root's parent must exist on the mirror host (the shared storage mounted); the role
makes the directory and refuses to make it on a host without that storage. Each
repository is fetched from its base URL, not from the host's `.repo` files, so a host
whose own repositories point at the mirror never fetches from itself.

## What a run does

`package-mirror.timer` starts `package-mirror sync` at `package_mirror_schedule`
(`Persistent=true`: a time missed while the host was down runs at its next start), at
the lowest CPU and disk priority and within `package_mirror_throttle` (dnf.conf(5)
`throttle`). For each repository, `dnf reposync`:

- takes the repository from its URL alone (`--repofrompath`, `--repo`), with the host's
  excludes ignored (`--disableexcludes=all`) and modular packages unfiltered;
- checks each package against the repository's key alone (`gpgkey`, several apart by a
  space, read by rpm into a keyring of that fetch; `--gpgcheck`: a package another key
  signed is not kept, and the run fails), whatever keys the host itself trusts;
- keeps the repository's own metadata (`--download-metadata`), deletes what upstream
  dropped (`--delete`), and, unless `newest_only` is false, only each package's newest
  version (`--newest-only`);
- fetches only `package_mirror_arches` (`--arch`; reposync's default is every
  architecture, so a repository with an aarch64 tree and source packages beside x86_64,
  as OpenHPC's, would bring all three): the mirror host's architecture and noarch by
  default. A package of another that an earlier run fetched goes with `--delete`.

Then `createrepo_c --update` makes the metadata list what was fetched: upstream's lists
every version and architecture, and dnf fails on one whose file the mirror does not hold
(reposync(8)). It reuses each unchanged package's entry, so it reads no package again
(seconds for OpenHPC, under a minute for EPEL), and keeps the additional metadata
(updateinfo, comps, modules). A repository whose reposync or createrepo_c fails publishes
nothing.

When every repository was fetched, the day's snapshot is published:

```
<root>/.sync/<name>/                    each repository in step with upstream
<root>/snapshots/<YYYY-MM-DD>/<name>/   packages hard-linked from .sync, metadata copied
<root>/latest -> snapshots/<YYYY-MM-DD>
```

A snapshot is built beside the others and moved into place whole, then `latest` moves to
it; a repository that failed leaves `latest` where it was. Packages are hard links, so a
snapshot costs only the packages that changed since the one before it and its metadata.
Snapshots past `package_mirror_keep` (oldest first) are removed, never one of
`package_mirror_pinned` or the one `latest` names. `sudo package-mirror show` lists them.

The run writes `package_mirror_repo_synced{repo}`, `package_mirror_repo_packages{repo}`,
`package_mirror_repo_sync_seconds{repo}`, `package_mirror_snapshots` and
`package_mirror_last_success_timestamp_seconds` (when the snapshot `latest` names was
made) to node_exporter's textfile directory. `PackageMirrorFetchFailed` says a
repository was not fetched, `PackageMirrorStale` that no snapshot was published for 3
days, and `PackageMirrorNeverReported` that none ever was, two days after the timer came
(roles/prometheus rules/package-mirror.yml).

## Reading a snapshot

```yaml
# config/group_vars/all.yml
package_mirror_snapshot: latest        # or a date, YYYY-MM-DD, kept in package_mirror_pinned
package_mirror_reads:                  # {repository id on the host: mirror repository}
  epel: epel-9
  docker: docker-rocky-9
```

Each host reads the snapshot in place (`file://<root>/latest/<name>/`), from its own mount
of the storage (`package_mirror_read`, `roles/deploy_defaults`). A repository a
role writes (`roles/package_repos`, tasks_from repo: Docker's, nginx's) names the mirror
in its file. One a release package shipped (`epel-release`, `ohpc-release`) is edited in
place, as its excludes are (`library/dnf_repo_mirror.py`), whichever of the package's
`.repo` files defines it (`epel-cisco-openh264` too): its baseurl, metalink and
mirrorlist lines stay, commented after `#deepops-mirror:`, and the mirror's baseurl is
added; the edit is claimed (`package_mirror_read:<package>`), and a repository that leaves
`package_mirror_reads` reads its own source again. A node image reads it the same way:
its build mounts the root read-only (`roles/warewulf`, `_warewulf_image_mounts`).

A name in `package_mirror_reads` that nothing reads from the mirror stops the run and is
said (`package_repos_mirrored`, `roles/package_repos`, names those that are): the
distribution's own repositories (baseos, appstream, crb, extras) are read from where
`os_updates_rocky_minor` says, never from here.

A repository read from the mirror is `skip_if_unavailable`: a host whose mount of the
storage is down (a parallel file system's client being repaired) still installs from its
other repositories, the Rocky Linux ones among them, and an install from the mirror's
says it finds no such package. The purge of unsourced packages reads with every
repository required (`roles/host_baseline`), so a missing mirror stops it rather than
making the mirror's packages look unsourced.

With `latest`, every host reads the same snapshot until the next fetch, so the nightly
updates of a day agree; a date holds them there until it is moved, the way
`os_updates_rocky_minor` holds Rocky Linux to a vault tree.

## Removing it

`package_mirror_root: ""` (or the host out of `[package-mirror]`) removes the timer, the
command and its configuration at the next deploy. The snapshots are data and stay; remove
the directory by hand once no host reads it.
