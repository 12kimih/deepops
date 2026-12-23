# Out-of-band management (BMC / IPMI)

## Why

A node whose operating system is gone -- hung partway through a shutdown, stopped at a
boot prompt, panicked -- answers nothing on the cluster network. Its BMC does: it runs
on standby power and stays reachable whenever the machine has AC. It is the only way to
read the console or cycle power without walking to the rack.

The catch is that a BMC is only useful if it was configured *before* it was needed. A
board that still holds its factory settings has no usable address, and on hardware
shipped since about 2019 the factory password is a per-board value printed on a sticker
inside the chassis. Discovering all of that during an outage costs hours.

`roles/bmc` removes that problem by configuring each host's BMC from the host itself.

## How the two paths differ

**In-band (KCS).** A host reaches its own BMC through `/dev/ipmi0`, over a bus on the
motherboard. No network, and no BMC credentials -- being root on the host is the
authorisation. This is what the role uses, and it is why a board whose factory password
exists only on a sticker can still be brought under management from Ansible.

**Out-of-band (LAN).** Everything reached from another machine -- serial-over-LAN,
power control, the web interface -- needs the BMC's own IP address and credentials.
Those are exactly what the in-band step establishes.

So the order is: configure in-band while the nodes are up, then rely on out-of-band
when they are not.

## What the role manages

| Variable | Scope | Meaning |
| --- | --- | --- |
| `bmc_channel` | site | IPMI LAN channel, almost always `1` |
| `bmc_user_name` | site | BMC account to manage; its numeric ID is derived from this |
| `bmc_ipsrc` | site | `static` or `dhcp` |
| `bmc_ipaddr` | **host** | the BMC's address, in `host_vars` |
| `bmc_netmask`, `bmc_gateway` | site | the rest of the LAN configuration |
| `bmc_password` | site | vault this; empty means "leave the password alone" |
| `bmc_password_format` | site | `20` on newer BMCs, `16` on older ones |
| `bmc_snmp_community_file` | site | a site secret file holding the SNMP community, made when missing (random, vaulted, 18 characters) |
| `bmc_snmp_community` | site | an explicit community instead (vault it); both empty leave it alone |
| `bmc_power_restore_policy` | site or **host** | what the BMC does when mains power returns: `previous` (on again if the host was on), `always-on` or `always-off` (what vendors ship: the host waits for its power button); `null` (default) leaves it alone |
| `bmc_fan_mode` | **host** | how a Supermicro board drives its chassis fans: `standard`, `full`, `optimal` or `heavy_io`; for a chassis whose GPUs throttle on heat while the fans have speed left; `null` (default) leaves it alone |
| `bmc_auth_types` | site | IPMI 1.5 authentication types left enabled at every level: `[]` turns IPMI 1.5 sessions off, `[md5]` keeps MD5 only; `null` (default) leaves them alone |
| `bmc_cipher_suites` | site | RMCP+ suites left open (up to ADMIN), e.g. `[3, 17]`; every other one is closed; `null` (default) leaves them alone |
| `bmc_cipher_index` | site or **host** | how the firmware reads the privilege list: `auto` (default, found by trying), `entry` or `number` |
| `bmc_cipher_readback` | site | open a session with each listed suite after closing them and fail on one without encryption (`true`) |
| `bmc_cipher_suite` | site | the one suite out-of-band calls (power, SOL) use, `3` by default; `bmc_cipher_suites` must keep it open |
| `bmc_mgmt_interface`, `bmc_mgmt_address` | **host** | this host's leg on the management network |

Every address, credential and hardening value is empty by default (`bmc_channel`,
`bmc_user_name`, `bmc_ipsrc`, `bmc_password_format` and `bmc_cipher_suite` have the
defaults shown in `roles/bmc/defaults/main.yml`), and an empty value means the role
leaves that setting alone. Running it against a host with no BMC, or a VM, is a no-op, unless that host has a
`bmc_ipaddr`: then the missing `/dev/ipmi0` fails the host rather than leaving its BMC
unconfigured.

### When the account is named something else, or is missing

`bmc_user_name` is what makes the role portable. It defaults to `ADMIN` because that is
Supermicro's factory account; other vendors ship a different one.

| Vendor | Factory account |
| --- | --- |
| Supermicro | `ADMIN` |
| Dell iDRAC | `root` |
| HPE iLO | `Administrator` |
| ASRock Rack / ASUS | `admin` |

If no account by that name exists, the role stops with a clear message rather than
creating one. Creating a BMC account means choosing a free slot, setting its privilege
and enabling it on the channel; getting that wrong locks out LAN access, and the failure
only shows up once the host is unreachable. Do it once by hand, then let the role own the
password from there:

```bash
ipmitool -I open user set name 4 svcadmin
ipmitool -I open user set password 4 '<password>' 20
ipmitool -I open user priv 4 4 1        # privilege 4 = ADMINISTRATOR, on channel 1
ipmitool -I open user enable 4
ipmitool -I open channel setaccess 1 4 link=on ipmi=on callin=on privilege=4
```

The anonymous account (user ID 1) is a separate question, and usually already answered:
check it before changing it.

```bash
ipmitool -I open user list 1
```

`IPMI Msg: false` with no channel privilege means it cannot open a session, which is
where most boards ship. Leave it alone in that state.

## How it stays idempotent

- **LAN settings** are read back with `ipmitool lan print` and written only where they
  differ from the desired value.
- **The password cannot be read back at all.** `ipmitool user test` verifies a password
  without changing it, so the role tests first and writes only when the test fails.
  This is what keeps repeated runs from reporting a change every time.
- **The user ID** is looked up from `bmc_user_name`, so the account is named in one
  place rather than configured twice and allowed to disagree.

## Procedure

### 1. Plan the addresses

Pick a range on the management network and assign one address per node in
`config/host_vars/<host>`:

```yaml
bmc_ipaddr: 192.0.2.11
```

Assigning them yourself is what makes the node-to-BMC mapping knowable: the role writes
each address from the node that owns it, so there is nothing to discover afterwards.

### 2. Set the site-wide values

In `config/group_vars/all.yml`:

```yaml
bmc_netmask: 255.255.255.0
bmc_gateway: 192.168.0.1
```

### 3. Choose a password and vault it

```bash
ansible-vault encrypt_string 'your-password' --name bmc_password
```

Paste the result into `config/group_vars/all.yml`. Newer BMCs enforce a complexity
policy -- 8 to 20 characters with mixed case, a digit and a symbol is a safe target.

### 4. Apply

```bash
ansible-playbook playbooks/utilities/bmc.yml
```

This playbook is deliberately **not** imported by `playbooks/slurm-cluster.yml`. It
writes firmware settings rather than OS state, and a wrong `bmc_ipaddr` moves a BMC out
of reach, so it is run on purpose rather than as a side effect of a cluster deploy.

The control node also needs a route to the management network. Set
`bmc_mgmt_interface` and `bmc_mgmt_address` on it and the role writes
`/etc/netplan/60-bmc-mgmt.yaml`, leaving the site's own netplan files untouched. The
leg alone, with no write to any BMC (the other plays set the BMC's own users, LAN,
cipher suites and SNMP):

```bash
ansible-playbook -K playbooks/utilities/bmc.yml -e hostlist=<host> --tags bmc-leg
```

It goes through `roles/netplan`'s transaction, one host at a time: the file is written
only when it differs, a way back is armed first (`netplan_rollback_seconds`, 300 s),
and `netplan apply` then reconfigures every link systemd-networkd manages on the host,
the one carrying SSH and NFS too (netplan 1.1 `apply.py`: `networkctl reload`, then
`networkctl reconfigure` of each managed link). A host that is not reached again within
the way back puts its previous files back and applies them by itself.

### 5. Verify

```bash
ansible-playbook playbooks/utilities/power.yml            # power status, every host
```

A second run of `bmc.yml` should report no changes.

## Power control

```bash
ansible-playbook playbooks/utilities/power.yml -e bmc_power_action=status
ansible-playbook playbooks/utilities/power.yml -e hostlist=gpu01 -e bmc_power_action=cycle
```

`bmc_power_action` takes `status`, `on`, `off`, `cycle`, `reset`, `soft` or `diag`. The play
runs from the control node against `bmc_ipaddr`, so it reaches a node whose OS is gone.
Anything but `status` and `on` refuses the machine running Ansible, and a Slurm compute
node that takes or runs jobs, as a reboot does: drain it first (a hung node Slurm
already counts DOWN passes), or pass `-e bmc_power_undrained=true` to act anyway.

A setting only the firmware setup screen changes (where the BMC's Redfish BIOS settings
need a licence) is reached the same way: `-e bmc_power_boot=bios` makes the host's next
boot stop in its setup screen, and with `bmc_power_action=reset` (or `cycle`) that boot is
now; open the BMC's remote console whenever convenient, the setup screen waits.

```bash
ansible-playbook playbooks/utilities/power.yml -e hostlist=gpu01 -e bmc_power_boot=bios -e bmc_power_action=reset
```

`bmc_power_boot` also takes `pxe`, `disk`, `cdrom`, `safe` and `diag`; it holds for one
boot only. It asks for the UEFI boot path (`bmc_power_boot_efi: true`); set it false
for a host booting in legacy BIOS mode.

### Hardware that needs a cold start

Some hardware comes back whole only from a cold start: devices (GPUs, NICs) drop off
the PCIe bus on a warm reboot until the next power cycle. For such a host set
`bmc_cold_reboot: true` in its host_vars and run `playbooks/utilities/bmc.yml -e
hostlist=<host>`. The role installs a systemd-shutdown hook
(`/usr/lib/systemd/system-shutdown/bmc-cold-reboot`): after a clean shutdown, as the
last step of every reboot, it asks the host's own BMC in-band (`/dev/ipmi0`, no
password on the host) to power-cycle the chassis with the power off for
`bmc_cold_reboot_off_seconds` (30; the BMC's own interval of about a second did not
bring a riser's GPUs back). It is its own flight recorder in the BMC's event log, which
outlives the power cut: its first action adds an OEM record naming the verb, and each way
out adds its own, so `ipmitool sel elist` after the boot shows how far it got ("OEM
record e0", ASCII `dpcr start-re`, then `dpcr cycling`, or `dpcr no-dev` / `dpcr
no-answe`); no record at all means systemd-shutdown never ran it. Slurm's `RebootProgram`
(`scontrol reboot`), the maintenance playbooks and a plain `reboot` therefore all shut
down cleanly first, then cold start. A poweroff stays a poweroff. A restart after a
kernel panic does not pass through the hook. If the BMC does not answer, the reboot
stays warm and NHC drains the node for its missing GPUs; `power.yml -e
bmc_power_action=cycle` then cold-starts it from outside. This is a workaround for a
hardware or firmware fault, so keep the vendor case open and set the value back to
`false` (which removes the hook) once a firmware or BIOS fix lands.

For the console, use `ipmitool` directly -- it is interactive, so it does not belong in
a playbook. Pass the same `-C` the role uses, or ipmitool negotiates its own and a board
that does not offer it answers `invalid role`:

```bash
IPMI_PASSWORD=... ipmitool -I lanplus -C 3 -H <bmc_ipaddr> -U ADMIN -E sol activate
IPMI_PASSWORD=... ipmitool -I lanplus -C 3 -H <bmc_ipaddr> -U ADMIN -E sel list
```

SOL leaves on `~.`, typed at the start of a line -- but so does ssh, and ssh sees it
first. Reaching the console over one ssh hop means `~~.`, or connect with `ssh -e none`
so the escape passes through. Run it inside tmux as well: a dropped ssh session takes
`ipmitool` with it, and a console is most needed exactly when the node is mid-boot.

A session killed that way can leave the payload held, which the next `sol activate`
reports as already active. `sol deactivate` clears it.

Serial-over-LAN only shows something if the node's kernel writes to the serial console,
and the GRUB menu only appears there if GRUB is told to use it too. `roles/serial_console`
does both, on by default (`serial_console_enabled`; every cluster deploy runs
`playbooks/generic/serial-console.yml`), from the next boot: a Warewulf node from the
image it was built into, whose node set's kernel arguments carry the console
(`roles/warewulf`). Which port SOL is wired to is a BIOS setting the OS cannot read
(`serial_console_port`, ttyS1 by default), so confirm it by attaching during a boot.

## When the head node does not come back

The head node usually holds the only leg on the BMC network, and every login elsewhere
leans on it (`/home` over NFS, the accounts' directory). So that a head node that does not
come back from a reboot needs nobody at the rack:

- **A second leg.** Give a second host `bmc_mgmt_interface` and `bmc_mgmt_address` (a
  free address on the BMC network): it gets the same netplan file, its BMC network is
  denied to users by `roles/egress_policy` like the head node's, and anything a site
  derives from `bmc_mgmt_interface` (`ingress_policy_forward_protected_interfaces`)
  follows it. `playbooks/utilities/bmc.yml -e hostlist=<host> --tags bmc-leg` puts the
  leg up and writes nothing to any BMC.
- **A login that needs no head node.** The last-resort account (`roles/break_glass`) is
  local on every host; with `break_glass_home_root` its home is on the host's own disk,
  and the role proves on every host that its login reads nothing from a network
  filesystem and needs nothing from the directory (`break-glass-check`).
- **A door from outside.** The administrators' keys live in their NFS homes and the
  ingress policy lets nothing new in from outside but the login node's ports, so the
  host declares `sshd_door_port` (`roles/network_defaults`): sshd listens there
  too and the ingress policy opens it, from that one setting. On that port only the
  last-resort accounts log in, by public key only (`Match LocalPort`). Their keys are the
  same on every host and port, the head node's too: the public keys of the people
  holding the admin role (`people.yml` `ssh_keys`), written by `roles/sshd` to a
  root-owned file per account under `/etc/ssh/door_keys` (`Match User`), never a home's.
  A key gone from the roster goes at the next `playbooks/generic/sshd.yml`;
  `sshd_door_port: 0` takes the port, its block and the opening away. With
  `sshd_door_methods: [publickey, password]` they may use their password there too, which `roles/sshd` allows
  only with the recovery password (`break_glass_password`). A fail2ban ban closes the
  door with every other port; while the
  site has a bot it makes a host's ban on every other one too (within five minutes), so
  come from an address that was never banned; `fail2ban-client unban <address>` lifts one
  on the host it is run on. A site may give every compute node the door (a group's
  `sshd_door_port`), so each is reached by itself when the head node is down. The
  ingress policy's per-address meter of new SSH connections counts the door too. Every session through it raises `BreakGlassLogin`, which names the key, unless the site reports no last-resort session (`break_glass_report_sessions: false`, for a last-resort account another party owns and uses on its own visits). `break-glass-check`
  proves the door on the host (listening, key only, keys root's, port opened); whether
  the site's own firewall passes the port to the host it cannot show.

Log in through the door so the shell reads no profile (a profile may reach for `/sw` or
a module tree on NFS), with an administrator's key from the roster:

```bash
ssh -p <sshd_door_port> -t <last-resort account>@<second host> bash --noprofile --norc
```

Try it while everything is up, from outside the cluster's networks: it is the same login
that has to work when the head node is down.

Then, from that host, with the BMC password typed rather than stored (`read -rs`):

```bash
read -rs IPMI_PASSWORD; export IPMI_PASSWORD
ipmitool -I lanplus -C 3 -H <head node bmc_ipaddr> -U <bmc_user_name> -E chassis power status
ipmitool -I lanplus -C 3 -H <head node bmc_ipaddr> -U <bmc_user_name> -E sel elist
ipmitool -I lanplus -C 3 -H <head node bmc_ipaddr> -U <bmc_user_name> -E sol activate
ipmitool -I lanplus -C 3 -H <head node bmc_ipaddr> -U <bmc_user_name> -E chassis power cycle
unset IPMI_PASSWORD
```

`sol activate` shows the console (GRUB's menu too, with `roles/serial_console`): pick the
previous kernel there under "Advanced options" when the new one does not boot. Leave SOL
with `~~.` over the ssh hop. `chassis power cycle` only when the console shows a hang.

## When the BMC addresses are unknown

If you inherit hardware that was never configured, the in-band procedure above is still
the shortest path: it needs no BMC address at all. Fall back on discovery only for
boards whose host will not boot.

With the control node patched into the management switch, every BMC answers IPv6
all-nodes multicast regardless of its IPv4 configuration:

```bash
ip link set <iface> up
ping -6 -c3 -I <iface> ff02::1
ip -6 neigh show dev <iface>
```

Each responder's link-local address works as an `ipmitool -H` target when suffixed with
the interface: `-H 'fe80::...%<iface>'`. The TLS certificate on port 443 names the
vendor, which tells you which default credentials to try.

## Cipher suites

`bmc_cipher_suite` is pinned rather than negotiated. Without `-C`, ipmitool 1.8.19 asks
the BMC which suites it supports and takes 17, else 3
(`src/plugins/lanplus/lanplus.c`), but that list is what the firmware supports, not what
`bmc_cipher_suites` left open: a BMC listing 17 with 17 closed refuses the session.
Which suites a board offers is firmware- and model-dependent, and a mixed fleet will not
agree:

```bash
ipmitool -I open lan print 1 | grep -E "Cipher Suites|Cipher Suite Priv"
```

How `Cipher Suite Priv Max` maps onto suites depends on the firmware. The IPMI 2.0
specification (rev 1.1, table 23-4) numbers parameter 24's levels "1st ... 16th Cipher
Suite", as parameter 23 numbers the listed suites "entry A" to "entry P": a position per entry
of the `RMCP+ Cipher Suites` list (with `1,2,3,6,7,8,11,12,15,16,17`, `XXaXXXXXXXaXXXX`
opens 3 and 17), which Intel's BMCs follow (Intel TA-1143). ipmitool's man page ("the
first character represents cipher suite 0"), FreeIPMI and OpenBMC read a position as the
suite number instead (the same string opens 2 and 10, and 17 has no position), and so
does other vendors' firmware (Launchpad bug 1916860). Boards
of one vendor differ, and a firmware update may change it.

Only a session tells for certain, so after closing suites the role opens one with each
suite the BMC lists, and suite 0, from the controller (`tasks/cipher_check.yml`, `chassis
power status` at USER level). Where they fit the other reading alone, it writes the list
by that one and tries again (`tasks/cipher_settle.yml`; a host may declare
`bmc_cipher_index`). It fails when a suite without encryption (0, 1, 2, 6, 7,
11, 15 or 16, the specification's table 22-20) opens or `bmc_cipher_suite` does not; the
message names the reading the sessions fit. `bmc_cipher_readback: false` skips it where
the controller does not reach the BMC network. `playbooks/utilities/site-facts.yml` runs
the same sessions on every host without failing and without changing anything.

Suite 3 (HMAC-SHA1 + AES-128) is the default here because it is the one every IPMI 2.0
implementation offers. Raise it only after checking that every board in the fleet lists
the suite you pick.

`bmc_cipher_suites` closes every suite it does not list, computed from that list as
the firmware reads it (`plugins/filter/bmc.py`): `[3, 17]` on the board above
writes `XXaXXXXXXXaXXXX` by entry; by number only suites 0 to 14 have a position, so a
list naming 17 is refused there. The role refuses a suite the board does not offer, a
suite without encryption, and a list without `bmc_cipher_suite`, which would cut off its
own out-of-band power control. It configures
over KCS, which uses no suite, so a mistake stays repairable in-band.

## Hardening

Factory BMCs leave weak paths open next to the strong ones. On a fleet that offers them:

```yaml
bmc_auth_types: []             # IPMI 1.5 sessions off: out-of-band calls use RMCP+
bmc_cipher_suites: [3, 17]     # RMCP+: AES with SHA1 or SHA256 integrity only
bmc_snmp_community_file: "{{ inventory_dir }}/files/bmc/snmp-community"   # not "public"
```

No setting fixes IPMI 2.0's RAKP exchange, which hands any client that names a valid
user a salted hash of its password to crack offline. Keep the management network
reachable from the management host alone; that, not the suites, is the boundary.
Preview with `--check --diff`, apply to one host, check out-of-band power control from
the management host (`playbooks/utilities/power.yml -e hostlist=<host>`), then the rest.

## Caveats

- **Wrong passwords lock the account.** BMCs typically disable an account after three
  bad attempts for several minutes. Test credentials against one BMC, not all of them,
  and never sweep an inventory with a guess.
- **The management interface is applied through roles/netplan** (`tasks_from: apply`)
  when its file's content changes: checked by `netplan generate`, applied with a timer
  that restores the previous configuration if the host cannot be reached again
  (docs/deepops/netplan.md). It only adds an interface, but it does touch networking.
- **Secrets never reach `ipmitool`'s arguments.** The password and the SNMP community go
  in on stdin (`ipmitool exec /dev/stdin`), where `ps` cannot show them, and the tasks
  set `no_log`.
- **Changing a BMC's LAN address drops any active out-of-band session.** The role runs
  in-band, so it is unaffected, but a console you have open elsewhere will disconnect.
