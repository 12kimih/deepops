# Software Modules

- [Software Modules](#software-modules)
  - [Introduction](#introduction)
  - [Installing EasyBuild](#installing-easybuild)
    - [Configuration](#configuration)
    - [Usage](#usage)
  - [OpenHPC's development environment](#openhpcs-development-environment)
  - [Miniforge (conda and mamba)](#miniforge-conda-and-mamba)
  - [Job examples](#job-examples)

## Introduction

Slurm clusters will frequently provide a bare-metal development environment in the form of "Environment Modules".
Environment Modules provide a convenient way to dynamically change the user's environment variables, such as `PATH` or `LD_LIBRARY_PATH`, to enable use of software installed in different locations.
This makes it easy to install multiple versions of the same software package and dynamically switch between them, such as different versions of CUDA or OpenMPI.

DeepOps installs the Lmod tool for managing your Environment Modules.
The [Lmod documentation](https://lmod.readthedocs.io/en/latest/) provides more information on using Lmod and writing Modules.

### `module` and the environment in every shell

Users never edit their startup files: `module` and the cluster's environment variables
work in bash and zsh, the only login shells the cluster supports
(`user_environment_shells`, `roles/user_environment_defaults`), in a login, an
interactive shell without a login (`srun --pty bash`), a command over ssh
(`ssh node module list`), a non-interactive zsh, and a bash script started from any of
them, as the [Lmod docs](https://lmod.readthedocs.io/en/latest/030_installing.html) ask.

- The cluster's own environment files are one list (`user_environment_files`):
  Lmod's init (`z00_lmod.sh`), the users' environment variables (`z10-cluster-tools.sh`),
  and the system CUDA's and the HPC SDK's paths where those are installed. Each role writes
  its file under that name in `/etc/profile.d`, and none prints anything.
- `roles/login_shells` installs every shell `people.yml` gives an active person, and bash
  (`login_shells`), on every host (an account whose shell a node lacks cannot log in
  there), and refuses a shell outside `user_environment_shells`. A login reads all of
  `/etc/profile.d` (Debian's zsh only through the role's block in `/etc/zsh/zprofile`). A
  shell started without a login reads the listed files and no other, through the role's
  hook at the top of `/etc/bash.bashrc` (which Ubuntu's bash reads in an interactive
  shell without a login and for a command sshd runs, bash(1) INVOCATION) and of
  `/etc/zsh/zshenv` (every zsh; the RHEL family's bash reads no system file then, and
  the skeleton's `~/.bashrc` reads `/etc/bashrc`, which reads all of `/etc/profile.d`
  with its output dropped): another package's file in `/etc/profile.d` may print,
  and a byte before a command's output breaks scp, rsync and git over ssh. A login skips
  the hook (it read the files already), and so does `zsh -f`. The last listed file,
  `zz-cluster-environment.sh` (`roles/login_shells`), exports `CLUSTER_ENVIRONMENT`
  (`user_environment_marker`): a shell started from one that read the files inherits
  what they set and reads them no more, a zsh only Lmod's init (a zsh inherits no
  function).
- `roles/cluster_tools` writes the users' environment variables, one list
  (`user_environment` over the defaults in `roles/user_environment_defaults`: the uv
  and pip caches inside a job, SHARED_HF_HUB_CACHE where the site has a model cache), as
  `/etc/profile.d/z10-cluster-tools.sh`; the Slurm task prolog gives a job the value that
  differs there (the package caches in the job's own `/tmp`). Each is a default: a value
  the user set wins.
- Each deploy proves it: `roles/lmod/files/lmod-shell-check.py` runs `module --version`
  as `nobody` with a clean environment in every way each supported shell starts, and the
  user-path suite (`scripts/validation/validate_user_paths.py`) checks every variable,
  `module` and that nothing else is printed, per shell (`env_<shell>_login`,
  `env_<shell>_command`) and for a real command over ssh (`env_ssh_command`).
- A script reads no startup file: a bash script and `bash -c` read the file `BASH_ENV`
  names, which Lmod's init exports in every session, and bash as `sh` reads none but
  takes the `module` function Lmod's bash init exports. So a `#!/bin/bash` script has
  `module` wherever it starts from a session, and a `#!/bin/sh` script only where `sh` is
  bash (the RHEL family) and it starts from bash: a zsh exports no function (Lmod's
  "Bash Shell Scripts"), and dash, the `sh` of Debian and Ubuntu, takes none (dash(1)
  exports variables alone). There a script that loads modules starts with `#!/bin/bash`.
- A job takes the submitting shell's environment, `BASH_ENV` with it. A task whose
  environment names no Lmod the node has (submitted from cron or a cleared environment,
  `--export=NIL`, or from a host whose Lmod is installed elsewhere) gets the node's
  init as its `BASH_ENV` from the task prolog (`task-prolog.d/55-lmod`, `roles/slurm`),
  so its bash batch script and srun steps define `module` and read the node's module
  path. `validate_user_paths.py` proves the job's shells (`job_module_shells`) and an
  `sh` started from a bash login (`env_sh_from_bash`, where `sh` is bash);
  `lmod-shell-check.py` the latter on every deploy.
- A cron job has no session and no prolog: begin it with `. /etc/profile.d/z00_lmod.sh`,
  or run its script as `bash -l script`.
- Root has no `module`: Lmod is built with `--with-allowRootUse=no` (`lmod_configure_args`),
  so a root login keeps the system's compilers and libraries in `PATH` and
  `LD_LIBRARY_PATH` instead of the standard set's, and reads no module tree. Deploys and
  the roles' checks load modules as an ordinary account. An administrator who wants
  modules as root runs `export LMOD_ALLOW_ROOT_USE=yes; . /etc/profile.d/z00_lmod.sh`.

DeepOps also provides tooling for managing Environment Modules with a general build
framework, EasyBuild, plus a dedicated `nvidia_cuda_toolkit` role for CUDA. EasyBuild
provides a selection of tested build recipes for common development tools and scientific
software packages, making it easier to install software without a tedious manual build
process. (The Spack role was retired in 2026-11: build with EasyBuild, or in a container.)

For **CUDA specifically**, the `nvidia_cuda_toolkit` role
(`slurm_install_cuda_toolkit: true`; `slurm-cluster.yml` or
`playbooks/slurm-cluster/nvidia-cuda-toolkit.yml` deploys it on the first slurm-master,
which owns the shared tree, and turning it off removes the toolkits) installs the newest patch of every
CUDA minor from `cuda_toolkit_oldest` (default 11.8) through the driver branch's CUDA
major, from the official NVIDIA runfiles into a shared `/sw/cuda/<version>` tree, with one
Lmod modulefile per minor: users `module load cuda/12.4` on any node (`cuda/12.4.1` loads
the same toolkit; the host driver is never touched). A bare `module load cuda` loads the
newest minor up to the CUDA release the driver branch ships with (`cuda_toolkit_default_from:
driver`; `newest` takes the newest minor that runs). A newer minor runs on the driver
through NVIDIA's forward compatibility libraries of its release, unpacked into its tree
where NVIDIA supports them on the driver's branch and put first by its module, so its
programs need the module loaded when they run; it is marked `(N)` in `module avail` and
says so when loaded. CUDA 13 builds for Turing and newer GPUs only (NVIDIA removed
Maxwell, Pascal and Volta from it): where every GPU the modules serve is older, no 13.x is
offered; where some are, 13.x is, says so when loaded, and the default is the newest 12.x
(`cuda_pre_turing_last_major`). Each module gives nvcc a host compiler it
accepts (`cuda_toolkit_host_gcc`; `roles/cuda_host_compiler` installs it on every host),
named by its path (`NVCC_CCBIN`, before 12.5 `-ccbin` in `NVCC_PREPEND_FLAGS`): the `g++`
first on `PATH` is whatever GCC module was loaded (OpenHPC's `gnu12` and newer), which an
older nvcc refuses; a user's own `-ccbin` still wins. The role builds a CUDA program with
every module as an unprivileged user, from a login shell with the site's default modules,
after installing. A site's earlier CUDA trees (`cuda_toolkit_replaces`: a directory of
toolkits named by version and the directory of their modulefiles) lose a minor once the
role's module of that minor built its program, and every minor below
`cuda_toolkit_oldest`; any other minor stays, and a directory goes once it is empty. The
toolkits' directory then holds a link per minor the modules serve, so a script or a
Makefile that names `<tree>/<minor>` builds with the toolkit that replaced it. A patch release replaces the previous patch of its minor without changing the
module name a job script loads. A toolkit exists only in its tree: the role installs one at a
time after checking free space (`cuda_install_free_gib`), deletes each runfile once installed,
and removes what the runfile writes host-wide (`/usr/local/cuda`, `/etc/ld.so.conf.d/cuda-*.conf`,
pkg-config and nsight desktop files pointing into the tree), so nothing outside a loaded module
resolves CUDA. This is the per-version, modules-based
alternative to the system-wide `nvidia_cuda` install -- see
[Choosing between similar roles and playbooks](../deepops/choosing-roles-and-playbooks.md).

## Installing EasyBuild

[EasyBuild](https://docs.easybuild.io/) is a software build and installation framework that allows you to manage (scientific) software on HPC systems in an efficient way.

To install EasyBuild using DeepOps, set `slurm_install_easybuild: true`; `slurm-cluster.yml`
deploys it, or on its own:

```bash
ansible-playbook -K playbooks/slurm-cluster/easybuild-modules.yml
```

EasyBuild and its builds go once on the host that owns the shared tree, the first
slurm-master; turning the switch off removes EasyBuild's venvs, modulefiles and
configuration from there, never what it built (`easybuild_prefix`). The `easy-build` role follows
the [official pip installation](https://docs.easybuild.io/installation/):

- **EasyBuild itself:** `pip install --require-hashes` into a root-owned venv per version,
  `/sw/software/EasyBuild/<version>`, from a requirements list pinned by sha256 (the
  `easybuild`, framework, easyblocks and easyconfigs sdists, and the setuptools that builds
  them, so pip fetches nothing unverified). The modulefile `EasyBuild/<version>` lands in
  the shared module tree, `/sw/modules/all`.
- **The build account:** EasyBuild refuses to run as root, so builds run as an
  unprivileged system account (`easybuild_user`, default `easybuild`). It owns only
  EasyBuild's own tree, `/sw/easybuild` (software, modules, sources), and its home
  `/var/lib/easybuild`, where builds unpack on local disk. The rest of `/sw` and the shared
  module tree stay root's.
- **Configuration:** `/etc/xdg/easybuild.d/deepops.cfg` (root, `0644`) sets the prefix, the
  module path, Lmod and Lua modulefiles. EasyBuild 5 reads `$XDG_CONFIG_DIRS/easybuild.d`,
  default `/etc/xdg`; `/etc/easybuild.d` (as the installation page still says) is only
  warned about and not read. The robot path is EasyBuild's default, the easyconfigs it
  ships.
- **Module trees:** the `lmod` role registers the shared tree (`lmod_module_paths`) on
  every node; the `easy-build` role adds `/sw/easybuild/modules/all` on every node while
  EasyBuild is installed on some host and takes it off every node once it is installed
  nowhere (`roles/lmod` `tasks_from: register` with `lmod_register_component`, as the HPC
  SDK's tree), so what EasyBuild builds is found everywhere and no tree nobody owns is on
  the module path.

EasyBuild 5 needs Lmod 8.0 or newer and Python 3.9 or newer for the venv
(`easybuild_python`). The venv uses the build host's interpreter, so `module load
EasyBuild` works on nodes with the same Python at the same path.

### Configuration

- `easybuild_version`: The EasyBuild release (the current default is in the [version table](../deepops/versions.md)). A new version needs its
  sdist checksums in `easybuild_sha256` (see `roles/easy-build/defaults/main.yml`).
- `easybuild_user`: The build account (default `easybuild`).
- `easybuild_prefix`: EasyBuild's own tree, the only part of `/sw` the build account owns
  (default `/sw/easybuild`).
- `easybuild_packages`: Easyconfigs to build with `eb --robot` as the build account, each a
  file name from the easyconfigs EasyBuild ships (find them with `eb --search <name>`) or
  the path to a site recipe. Dependencies are built too; something already installed is
  not rebuilt, and the task reports changed only when something was built. Default `[]`.

To run EasyBuild by hand, become the build account with a login shell:

```bash
sudo -u easybuild bash -l
module load EasyBuild
eb --search zlib
eb --robot zlib-1.3.1-GCCcore-14.2.0.eb
```

### Usage

Once you have built software with EasyBuild, `module avail` lists it on every node:

```bash
login01:~$ module avail

------------------------------- /sw/modules/all --------------------------------
   EasyBuild/5.4.2    cuda/12.9

---------------------------- /sw/easybuild/modules/all ----------------------------
   GCCcore/14.2.0    binutils/2.42    zlib/1.3.1-GCCcore-14.2.0
```

You can then load a chosen module using `module load`.
Loading a module will change your active environment variables (such as `PATH`) to add the software package in question to your environment.

```bash
login01:~$ module load zlib/1.3.1-GCCcore-14.2.0
login01:~$ echo $EBROOTZLIB
/sw/easybuild/software/zlib/1.3.1-GCCcore-14.2.0
```

For more information on using EasyBuild, see the [EasyBuild documentation](https://docs.easybuild.io/).

## When the software tree's file server is gone

Lmod looks at every tree of the module path at the start of each session, and the default
modules are read from one. So the first file a session reads (`/etc/profile.d/00-cluster-software.sh`,
`roles/lmod`) asks the tree at `sm_prefix` for an answer. Where there is none within
`lmod_tree_answer_seconds` (20), the session starts without modules and says so on stderr;
it used to wait for as long as the server was gone, a last-resort account's session too.
While the account has a session open, its next ones do not wait again: for a minute none
asks, then one does for 2 seconds. So a deploy still reaches the host, whose tasks each open
a shell of its account. An account without a session waits the whole time at its next login.
A new login, or a login shell started from such a session, has the modules again within a
minute of the server's return. A person whose home is on the same server still waits for
the home itself.

## OpenHPC's development environment

On a cluster whose nodes share OpenHPC's tree (`/opt/ohpc/pub`), `slurm_enable_openhpc_software:
true` installs OpenHPC's compilers, MPI stacks, libraries, tools and default `ohpc` module
there (`roles/openhpc_software`, `playbooks/slurm-cluster/openhpc-software.yml`), with dnf
on the first slurm-master as OpenHPC's install guide does on its head node (section 8),
from OpenHPC's repository (`slurm_enable_openhpc_repos`, the line `openhpc_repos_releases`
names). Put `/opt/ohpc/pub/modulefiles` in `lmod_module_paths` and the `ohpc` module in
`lmod_default_modules` to give every login OpenHPC's default environment.

- `openhpc_software_packages`: the packages or OpenHPC meta-packages, each the newest of
  the line. Every other installed `*-ohpc` package is upgraded with them (Appendix B),
  except those matching `openhpc_software_held` (an `intel-*-ohpc` package requires the
  oneAPI release it was built for). A node image upgrades the `*-ohpc` packages it
  carries beside the tree (`pmix-ohpc`, which the tree's Open MPI loads) at every build,
  as Appendix B upgrades the compute image; a running node takes them at its next boot.
- `openhpc_software_upgrade: false` leaves what is installed at its version: the list
  only adds what is missing. An upgrade replaces a package's versioned tree (an Open
  MPI, a UCX) under the modules users load, so a site adds a new compiler family beside
  the one its users run and upgrades or retires the old one later, announced.
- `openhpc_software_absent`: shell patterns of the installed packages the site retires
  (an older compiler family's stack). They go once the list is installed, through
  `roles/host_baseline`, which names everything it removes; programs built against them
  stop running. A default environment package (`lmod-defaults-*` on Rocky Linux 9,
  `modules-defaults-*` on 10) installs after them: each ships the same `ohpc` module.
- Every OpenHPC package requires `lmod-ohpc` (on Rocky Linux 10 the module tool it
  provides, `environment(modules)-ohpc`). On that host it stays installed as their
  dependency, but `roles/lmod` keeps its own files off disk (rpm's `%_netsharedpath`,
  `lmod_packaged_kept_paths`), so deepops' Lmod is the host's `module` as on the nodes.

## Miniforge (conda and mamba)

`slurm_enable_miniforge: true` installs conda-forge's Miniforge
(`roles/miniforge`, `playbooks/slurm-cluster/miniforge.yml`) into
`/sw/software/miniforge/<version>` on the first slurm-master, from the release's installer
checked against its published sha256, as `module load miniforge`. The module has the shell
read conda's own setup (`etc/profile.d/conda.sh`, and `mamba.sh`), so
`conda activate` works in bash and zsh without `conda init`; the role checks that as an
unprivileged user after installing. The base environment is shared and read-only: users
create theirs (`conda create -n myenv python=3.12`), which conda puts in `~/.conda/envs`.

Its only channel is conda-forge. Anaconda's repository (the `defaults` channel) needs a paid
plan for a for-profit organization of more than 200 people, and is free to an academic
institution only for each person who signed Anaconda's Academic EULA (renewed yearly) and
for non-commercial, educational use: a cluster that offered Anaconda to everyone leaves
that to each user. `miniforge_condarc` sets the base installation's own conda settings
over the installer's (more channels, such as bioconda). `miniforge_replaces` names a site's earlier conda
trees: they go once Miniforge works, with conda's init block in `/etc/skel` that names
one of them.

When a deploy brings a newer release, the one before stays with its module for
`miniforge_keep_days` (365) from that day: `conda init` writes the versioned path into
`~/.bashrc`, and job scripts and running jobs name it. `module load miniforge` gives the
newest at once. The day is in `<release>/.deepops-replaced`; the first deploy after the time
is over removes both.

People's own files keep naming a tree that went, such as the block `conda init` wrote into
each `~/.bashrc`; that block finds nothing and does nothing. On a cluster whose users are
used to finding `conda` in every shell, put `miniforge` in `lmod_default_modules`: each
login and each shell then has this Miniforge's `conda` and `mamba` (its `condabin`, never
its Python), so `conda activate` and people's environments go on working with no change to
their files. What names the old path itself has to change: a script that reads
`<old tree>/etc/profile.d/conda.sh` (leave the line out), and a venv made with the old
tree's python (make it again).

## Job examples

`slurm_enable_job_examples: true` writes worked job scripts for users to copy into
`/sw/examples` (`job_examples_dir`) on the first slurm-master (`roles/job_examples`,
`playbooks/slurm-cluster/job-examples.yml`): a CPU job, an array, the smallest GPU job,
PyTorch on one node and on two, a container, and a job that survives preemption. They are
templates: the GPU type and the GPUs per node come from the cluster's submit policy
(`slurm_job_submit_policy`), so every script is one the cluster takes. The login banner
names the directory, and `validate_user_paths.py --tiers policy` asks Slurm about each
script (`job_examples`). The directory is the role's whole: another file there goes at the
next deploy.
