# Administrator sudo on a Slurm cluster with a directory

Granting sudo through the `sudo` **group** gives two different answers on the same
node depending on how you got there. This document explains why, and how this repo
grants it through a directory **netgroup** (NIS or LDAP) instead.

## The problem

A user's supplementary groups are resolved in two different places:

| Path | Where groups are resolved |
|---|---|
| Slurm job (`srun`, `sbatch`) | the **submit/controller** node, shipped as numeric GIDs (`send_gids`, default since 20.11) |
| Direct SSH login | the **node itself**, via its own `nsswitch.conf` |

So `sudo` group membership on the head node grants sudo *inside jobs* on every compute
node but not over SSH to those same nodes, and membership on a compute node does the
reverse. Whenever the two member lists drift apart -- and nothing keeps them in step --
some people hold root inside jobs on every compute node while having no sudo at all
over SSH, and others the other way around. Neither state is visible from looking at
one node.

Making the group consistent is not possible. `sudo` is gid 27, in the OS's own range,
which no directory publishes (NIS's `/var/yp/Makefile` drops every GID below
`GID_MIN`; an LDAP directory holds only the cluster's own groups). Editing `/etc/group` on each node by hand fixes only the SSH path,
because job credentials never consult it.

There is a second, independent thing to check: whether a password can be verified on the
compute nodes at all. If it cannot, a password-requiring sudo rule can never succeed
there no matter what the netgroup says. Confirm by behaviour, as the user, on the node:

```sh
sudo -v        # prompts and returns 0 => a password-requiring rule works here
```

## The fix: a netgroup

A netgroup is matched by **name** through `innetgr(3)`, not by a numeric id. That
sidesteps both the GID range and the numeric-GID path, so one definition in the
directory gives every node the same answer by every path.

1. Publish the netgroup (`directory_netgroups` in `config/group_vars/all.yml`):

   ```yaml
   directory_netgroups:
     - name: "{{ cluster_sudoers_netgroup }}"
       users:
         - alice
         - bob
   ```

   The directory server publishes it (`nis_server` renders `/etc/netgroup` and rebuilds
   the maps; `ldap_server` writes a `nisNetgroup` entry). Membership is **declarative**
   -- deleting a name here revokes that person's sudo on the next run. In practice the
   users are `people_admins`, the roster's role admin.

2. Name it once in `config/group_vars/all.yml`:

   ```yaml
   cluster_sudoers_netgroup: cluster_admins
   ```

3. `cluster_sudoers` then installs one rule per node:

   ```
   +cluster_admins ALL=(ALL:ALL) ALL
   ```

On Ubuntu 26.04 `sudo` is sudo-rs, which reads no netgroup: it passes over the rule, and
nobody in the netgroup has sudo. The role then switches the host to the original sudo,
which Ubuntu installs and supports beside it (`update-alternatives --set sudo
/usr/bin/sudo.ws`), before it writes the rule, and back to the distribution's own once
`cluster_sudoers_netgroup` is empty (`cluster_sudoers_original_sudo`).

The rule **requires a password by default** (`cluster_sudoers_nopasswd: false`). Set
`cluster_sudoers_nopasswd: true` only where the `sudo -v` check above fails.

An unattended deploy has nobody to type a password. Name the login it comes in as in
`cluster_sudoers_nopasswd_logins`: its sudo asks for none, every other administrator's still
does. Each login must be among `cluster_sudoers_local_members`. Whoever gets into such an
account has root, so name as few as possible.

## Safety

Every rule is checked with `visudo -cf` *before* it is installed, and the whole
configuration is re-checked with `visudo -c` at the end of the run. The role also
fails rather than install a rule whose netgroup does not resolve on that node, since
such a rule grants nothing.

Run it against one node first and confirm sudo still works there:

```sh
ansible-playbook -l <one-node> playbooks/generic/cluster-sudoers.yml
```

**Break-glass.** The stock `%sudo ALL=(ALL:ALL) ALL` rule in `/etc/sudoers` is left
untouched, so a **local** account that is in the local `sudo` group *and* has a local
password entry keeps sudo even if the directory is unreachable. Set
`cluster_sudoers_local_groups: ["{{ deepops_admin_group }}", adm]` (sudo, wheel on the RHEL family; adm reads every
log); `cluster_sudoers_local_members` (by default the roster's administrators,
`people_admins`) and `cluster_sudoers_local_people` (by default every login the roster
names) need nothing more, and
the role puts the listed administrators who have an account on each node, its own or the
directory's, in those groups and takes everyone else the roster names out; someone taken off the list loses it
on the next run. sudo, sshd (`sshd_admins_only`) and Slurm (a partition's `AllowGroups`)
know an administrator by that group. A member the roster does not name (a system account such as syslog in
adm, one a package added) stays. Confirm at least one
local account among them exists on every node: if the directory goes down and no local path exists
(SSSD's cache carries logins only for those who logged in before), nobody can sudo
anywhere.

A last-resort account (people.yml role `break_glass`, which requires `admin`; the installer's account, used at the KVM switch) keeps its sudo and its own
way in. `playbooks/generic/break-glass.yml` (`roles/break_glass`, in the Slurm deploy)
adds a PAM session hook on every host that writes the time, service, terminal and
remote host of each session such an account opens (console, SSH, su, sudo) to
node_exporter's textfile directory; the hook is optional and its command always
succeeds, so it never blocks a login. `BreakGlassLogin` (severity info: a record in the
administrators' channel, no mention) says each session for an hour after it opened,
and how it was let in (a password, whose key).

While the NFS homes hang, an administrator's own login does too. From the head node,
`sudo -u <last-resort account> ssh <host>` gets in without a key (host-based
authentication, `sshd_hostbased_group`), then `sudo -i` with the recovery password. Such
a session raises no alert: sudo's log on the head node names the person.

With `break_glass_home_root` (a directory on each host's own disk) the account's home
is there, so its SSH login works while the head node, and the `/home` it exports, is
down; the role then proves on every host that the login reads nothing from a network
filesystem and needs nothing from the directory server, and refuses a host where it
does (`files/break-glass-check`: the account and its password local, `files` first in
nsswitch, home and shell local, every `AuthorizedKeysFile` local, no directory module in
sshd's PAM stacks that could stop it, every motd script local, its sudo by a local group
and the local password). A reinstalled host gets the account from the roster.

`break_glass_password` (vaulted, `roles/people_defaults`) is the one password of these
accounts and of root on every host, set in the host's own files; the directory then holds
none for them, so a host whose files lack the account is given it first, with the
roster's IDs. root's is for the console, where the rescue and emergency modes ask for it
and no other; sshd refuses root a password. The BMCs may take the same one
(`bmc_password: "{{ break_glass_password }}"`, at most 20 characters). To hand it over,
change that value and run `ldap-server.yml`, `break-glass.yml` and `utilities/bmc.yml`.
Without it a host keeps the passwords it has, and a reinstalled one needs `passwd <login>`
as root, which the refusal names. An account the host already has keeps its IDs.
`root_access_state: absent` then removes root's SSH keys everywhere
(`playbooks/generic/root-access.yml`), on each host where that login is proven. Without `break_glass_home_root` the role says
on each host what the login still needs. What only an outage proves: SSSD answering the
account check "unknown" in time with its server gone, and motd scripts that wait on the
network while running. See [bmc.md](../deepops/bmc.md#when-the-head-node-does-not-come-back).

## Commands by their names

Every command deepops installs for administrators is in `/usr/local/sbin` or
`/usr/local/bin`, and its alerts, guides and docs name it alone (`sudo host-drift`). Which
directories sudo looks in is its `secure_path`, whatever the caller's own `PATH` holds:

| | `secure_path` in the distribution's `/etc/sudoers` |
|---|---|
| Ubuntu 24.04, 26.04 | `/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin` |
| Rocky Linux 9, 10 | `/sbin:/bin:/usr/sbin:/usr/bin` |

So on the RHEL family `cluster_sudoers` writes `/etc/sudoers.d/deepops-secure-path` with
Ubuntu's order, on every host it runs on; sudo reads it after `/etc/sudoers`, and the later
setting holds. The distribution leaves `/usr/local` out because it cannot know who may write
there: the role looks first, and where anyone but root may write in `/usr/local`,
`/usr/local/sbin` or `/usr/local/bin` it takes the file away and fails, naming the
directory. `tests/cluster-sudoers/test_sudo_commands.py` holds every `sudo` command in the
alerts, guides, messages and docs to one that is in that path.

## Unmanaged drop-ins

`playbooks/bootstrap/bootstrap-sudo.yml` grants permanent passwordless root to
**whoever runs it**, on every host it touches, as `/etc/sudoers.d/<their-name>` (each
character but letters, digits, `_` and `-` made `_`: sudo skips a name with a dot).
Such a file grants root independently of any group, so `getent group sudo` does not
show it. It is therefore run by hand on a new node only (`-l <new-node>`; it refuses to
run without a limit), never as part of the cluster deploy playbooks, and the grant is
removed once the node is in the cluster.

`cluster_sudoers` **reports** every drop-in it did not write, on every run, with a netgroup
or with local groups alone. Set
`cluster_sudoers_prune: true` to delete them, after reviewing the reported list. The
grant of the login the run itself comes in as stays while `sudo -l -U <login>` shows it
no other grant, and every prune is made with a way back: unless `become` works again
over a new connection afterwards, the host puts the removed drop-ins back by itself
after `cluster_sudoers_way_back_seconds` (120).

Two things are never touched:

- **Anything a package owns.** Ownership is asked of `dpkg`/`rpm` rather than matched
  against a list of names, so a drop-in a package ships is
  covered without being listed.
- **`cluster_sudoers_keep`**, for files no package owns that must survive. The defaults
  are `README`, `root` and `90-cloud-init-users` -- the last being the only sudo path on
  a stock cloud image.

The report separates two categories:

| | meaning |
|---|---|
| **active** | no package owns it and sudo honours it |
| **inert** | sudo **skips** it, because the name contains a dot or ends in `~` |

To audit by hand:

```sh
ansible all -m command -a 'ls /etc/sudoers.d/'
```

## Related

- [Docker access from inside Slurm jobs](docker-in-slurm-jobs.md) -- the same
  numeric-GID mechanism, solved with a published group rather than a netgroup, because
  the Docker socket needs an actual GID to be owned by.
- `playbooks/utilities/check-id-consistency.yml` -- asserts published groups resolve to
  their pinned GID on every node.
