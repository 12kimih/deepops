# Mirror RPM Repos

Setting up offline mirrors for RPM repositories

- [Mirror RPM Repos](#mirror-rpm-repos)
  - [Introduction](#introduction)
  - [Identifying package repositories to mirror](#identifying-package-repositories-to-mirror)
  - [Downloading package repositories on a machine with Internet access](#downloading-package-repositories-on-a-machine-with-internet-access)
  - [Transferring repositories to offline network](#transferring-repositories-to-offline-network)
  - [Create mirrors on offline network](#create-mirrors-on-offline-network)

## Introduction

Most of the software necessary to run GPU-enabled applications on RHEL-family servers (RHEL, Rocky Linux, AlmaLinux) is available via RPM repositories.
In order to deploy this software in an offline environment, the most straightforward path is to mirror the repositories in your offline network.

## Identifying package repositories to mirror

In order to mirror package repositories to use offline, you must first identify which repositories contain the software you need.

DeepOps assumes that a full mirror of your Linux distribution repositories will be available for package installs.
If you do not already have mirrors of the distribution repositories available, please follow the
[instructions provided by Red Hat for creating these mirrors](https://access.redhat.com/solutions/23016).

The driver packages build their kernel modules with DKMS, so the mirror must also
carry the `kernel-devel` and `kernel-headers` packages matching every installed
kernel, including one a DKMS run pulls in.

The following additional RPM repositories are commonly used for GPU-enabled systems deployed by DeepOps:

- [Fedora Extra Packages for Enterprise Linux (EPEL)](https://fedoraproject.org/wiki/EPEL)
- NVIDIA CUDA repository: [repo file for EL9](https://developer.download.nvidia.com/compute/cuda/repos/rhel9/x86_64/cuda-rhel9.repo), [repo file for EL10](https://developer.download.nvidia.com/compute/cuda/repos/rhel10/x86_64/cuda-rhel10.repo)
- NVIDIA Container Toolkit repository: [repo file for RPM-based distributions](https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo)
- Docker CE repository: [repo file](https://download.docker.com/linux/rhel/docker-ce.repo)

These repo files provide the following repository IDs, which will be needed by `reposync` below:

- epel
- cuda-rhel9-x86_64 or cuda-rhel10-x86_64
- nvidia-container-toolkit
- docker-ce-stable

To discover a complete list of repositories needed for your particular workload,
we recommend configuring a server with Internet access with the necessary software and validating your list against the contents of `/etc/yum.repos.d`.

## Downloading package repositories on a machine with Internet access

On a RHEL-family machine with Internet access, install the `dnf-plugins-core` package, which provides `dnf reposync`:

```bash
sudo dnf install dnf-plugins-core
```

Then install the EPEL repository if your workload requires EPEL packages.
For example, on EL9:

```bash
sudo dnf install https://dl.fedoraproject.org/pub/epel/epel-release-latest-9.noarch.rpm
```

Then, for each of the other repo files, install the file into the `/etc/yum.repos.d` directory.
For example, if using the list of repositories from the previous section:

```bash
cd /etc/yum.repos.d
sudo wget https://download.docker.com/linux/rhel/docker-ce.repo
sudo wget https://developer.download.nvidia.com/compute/cuda/repos/rhel9/x86_64/cuda-rhel9.repo
sudo wget https://nvidia.github.io/libnvidia-container/stable/rpm/nvidia-container-toolkit.repo
```

For each of the repositories you wish to mirror, run the `reposync` command to download the contents of the repository.
This command will use the repository ID from the repo file to identify the repository to be downloaded.

In this example, we're downloading our packages to the local path `/var/repos`, but you may substitute a different path where you want to download packages:

```bash
sudo dnf reposync --repoid=docker-ce-stable --downloadcomps --download-metadata --download-path=/var/repos
```

Repeat this for each repository ID you wish to mirror.

At this point, you should have one subdirectory for each of the repositories you chose to mirror, e.g.:

```bash
ls /var/repos/
docker-ce-stable  nvidia-container-toolkit
```

Because of `--download-metadata`, each directory is already a usable repository; there is no need to run `createrepo_c` on it.

Also download each repository's GPG key (the `gpgkey` URL in its repo file), so that the offline hosts can verify the packages.
The NVIDIA Container Toolkit repository signs its metadata rather than its packages
(`repo_gpgcheck=1`, `gpgcheck=0` in its repo file), so its mirror must also hold
`repodata/repomd.xml.asc` beside `repomd.xml`; copy it from
`https://nvidia.github.io/libnvidia-container/stable/rpm/<arch>/repodata/` if the
download left it out, or dnf refuses the mirror.

## Transferring repositories to offline network

After downloading the repository contents, you will need to transfer the downloaded files to your offline network.

There are many ways to do this, depending on your local setup!
You should use the mechanism that gives you the best performance and ease-of-use in your environment.

One common way to accomplish this transfer is to bundle the downloaded files into an ISO file, which can then be moved to the offline environment or "burned" to a DVD or external USB drive.

```bash
sudo dnf install xorriso
sudo xorriso -as mkisofs -R -J -o /tmp/packages.iso /var/repos
```

(`-R -J` keep the long file names; a plain ISO 9660 image truncates them.)

## Create mirrors on offline network

Once the repository contents have been transferred to the offline network, they need to be made available as repositories for package installs.
Your offline environment may already have a package server, and there are many free and commercial solutions to do this!

If you don't already have a package server, the following process shows a minimal approach using an Apache httpd server.

First, in the offline network, pick a machine to use as your package server.
We will assume the use of the Apache httpd server and that the web root is `/var/www/html`:

```bash
sudo dnf install httpd
sudo systemctl enable --now httpd
sudo mkdir /var/www/html/repos
```

Then extract and copy your downloaded package files to `/var/www/html/repos`.

At this point, the downloaded package repositories should be available on your offline network via the package server.
Do not write repo files on the cluster hosts by hand: DeepOps writes each repository it
uses itself (and removes `/etc/yum.repos.d/docker-ce.repo` and `cuda-rhel<N>.repo`), so
point its variables at the mirror instead. The roles append the upstream paths to each
base, so keep each mirror in its upstream layout (copy the reposync output into it, or
link it there):

| Variable | The role reads | So the mirror holds |
|---|---|---|
| `docker_rocky_repo_base_url` (key: `<base>/gpg`), Rocky Linux | `<base>/$releasever/$basearch/stable` | `<base>/9/x86_64/stable/` with `repodata/` |
| `docker_rh_repo_base_url` (key: `<base>/gpg`), RHEL | `<base>/$releasever/$basearch/stable` | `<base>/9/x86_64/stable/` with `repodata/` |
| `nvidia_container_toolkit_repo_base_url` | `<base>/stable/rpm/$basearch` | `<base>/stable/rpm/x86_64/` |
| `package_repos_cuda_base` | `<base>/rhel<N>/x86_64/` and its keys there | `<base>/rhel9/x86_64/` with the `.pub` key files |

```yaml
docker_rocky_repo_base_url: http://<my-package-server>/repos/docker/linux/rocky
docker_rh_repo_base_url: http://<my-package-server>/repos/docker/linux/rhel
nvidia_container_toolkit_repo_base_url: http://<my-package-server>/repos/libnvidia-container
package_repos_cuda_base: http://<my-package-server>/repos/cuda/repos
```
