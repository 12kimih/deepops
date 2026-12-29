# Egress policy

`roles/egress_policy` limits where users' processes may connect outside the cluster,
sets client SSH defaults for every user, and reports what a firewall cannot block.
`roles/ingress_policy` decides what may reach each host (below). `roles/dns_resolver` gives every host a local
resolver that blocks tunnel services by name. Both are off until
`slurm_enable_egress_policy` and `slurm_enable_dns_resolver` are true;
`playbooks/generic/egress-policy.yml` and `playbooks/generic/dns-resolver.yml` run
them on their own.

## What it enforces

One nftables table, `inet egress_policy`, owned by this role alone. It is loaded by
`egress-policy.service` before the network comes up, and replaced in one transaction
on every change, so there is no moment without it. Docker's, Tailscale's and any
other table are left alone (the ruleset never flushes anything but its own table).

Outbound, for a **user** (a uid in `egress_policy_restricted_uids`, by default
1000-60000 and the subordinate uids above 65535 that rootless containers run as):

| Destination | Allowed |
|---|---|
| this host (its local resolver included) | everything |
| DNS (53, and DNS over TLS on 853) to any other address | rejected, internal resolvers included |
| the cluster's networks (`cluster_networks`) | everything else |
| anywhere else, TCP 80 and 443 (`egress_policy_unlimited_tcp_ports`) | everything |
| anywhere else, TCP 25 (`egress_policy_denied_tcp_ports`) | rejected at once (ICMP administratively prohibited) and logged with the uid |
| anywhere else, every other TCP port (SSH on 22 or any other) | new connections through a token bucket per user and destination address (30 at once, then 20 a minute), and a node-wide one (on `[slurm-login]` hosts 1200, then 600 a minute; elsewhere 120, then 60) |
| anywhere else, UDP and ICMP | UDP 123 (NTP), 3478 and 41641 (Tailscale's; `egress_policy_allowed_udp_ports`), ICMP echo (ping); not UDP 443 (QUIC); anything else rejected at once and logged with the uid |

Not limited: root and system accounts (below 1000), systemd's DynamicUser range and
`nobody` (60001-65535, which containerized services such as Prometheus run as),
traffic without a socket (forwarded packets, the kernel's NFS client), replies to
accepted connections, and the uids in `egress_policy_exempt_uids` (by default the
deployers, people.yml role `deployer`). A VPN daemon running as root (tailscaled) keeps working. A
user's own tailscaled (userspace networking) reaches its tailnet through Tailscale's
relays over 443 when its direct paths are closed; by default users may run it
(`egress_policy_tunnel_programs_allowed: [tailscaled]`) and UDP 3478 (STUN) and 41641 are
open in `egress_policy_allowed_udp_ports` for its direct connections; a site that allows
no tunnel sets them to `[]` and `[123]`. It allows no Tailscale Funnel,
which serves a port to the whole internet: a user's tailscaled whose serve configuration
lets one through (read every minute at its socket, LocalAPI `serve-config`, `AllowFunnel`)
is the tunnel program `tailscale funnel`, and so is the foreground `tailscale funnel`
command; it is ended as any other unless the site lists `tailscale funnel` in
`egress_policy_tunnel_programs_allowed` too. One whose configuration cannot be read (its
socket removed) counts as one. Nor does it allow one that offers its tailnet more than the
host itself: a tailscaled that advertises routes (a subnet router) or an exit node
(LocalAPI `prefs`, `AdvertiseRoutes`) opens the cluster's networks to devices outside, and
is the tunnel program `tailscale routes`, held to the same rules. Root's tailscaled is the administrators', whose Funnel the
tailnet's policy grants (its `funnel` node attribute, tailscale.com/kb/1223/funnel).

This closes cloudflared's tunnel (its edge port is 7844), Gradio's `share=True` (7000) and
ad-hoc tunnels on other ports. A tunnel over 443 (ngrok, VS Code's `code tunnel`) cannot
be told from web traffic by port: the resolver below closes it by name.

### DNS: the local resolver

`roles/dns_resolver` runs unbound on 127.0.0.1 on every host, forwarding to the site's
resolvers (`dns_resolver_upstreams`; without them it resolves from the root servers).
Before switching the host over the role checks that unbound resolves and answers a
blocked name as it should (below), then points whoever names the host's resolver at it, read
from the host (a hand-written `/etc/resolv.conf`, which would go past both, is refused):

- **systemd-resolved (Ubuntu)** forwards every name to it alone (`DNS=127.0.0.1` with
  the routing domain `~.`, so no link's server, from DHCP or netplan, answers a blocked
  name), and `/etc/resolv.conf` stays Ubuntu's link to resolved's stub, 127.0.0.53. The
  address every client holds never changes: a container copies `/etc/resolv.conf` when
  it starts (docker, enroot, podman), and one started before the resolver keeps working
  (on 2026-12-02 the stub was turned off and every running container lost DNS,
  Alertmanager's notices and heartbeat with it). The role checks that the stub answers
  as unbound does.
- **NetworkManager (Rocky Linux 9)** writes `/etc/resolv.conf` with 127.0.0.1 as its one
  server (its global DNS settings, which override every connection's) and the search
  list as it was. A program and a container keep the servers they read when they
  started, so switch a host over while nobody's job runs on it. Docker's bridge
  containers cannot reach the host's loopback and take `daemon.json`'s `dns`.

Red Hat's unbound package is set up for a network's resolver, and the role sets that
aside (`tasks/packaged_redhat.yml`): its copy of the root zone, which would answer past
the site's resolvers, and its fetch of the DNSSEC trust anchor at every start. The
anchor it ships is the root's key of 2017 alone, and the root zone is signed with the
key of 2024 since 2026-10-11, so the role brings it up to date first; without that every
name fails. `-e dns_resolver_state=absent` takes the drop-in away: the host's own
servers answer again.

Every name is validated by DNSSEC but the time servers' (`chrony_upstream`,
`domain-insecure`): a signature is valid between two dates, so a host that lost its clock with
its power finds no name at all, and without its time servers it would never get the time back.

unbound blocks `dns_resolver_blocked_domains` and every name below them:
the control endpoints and public URLs of tunnel and expose services (ngrok,
trycloudflare and cfargotunnel, VS Code dev tunnels, localtunnel, localhost.run,
serveo, bore, pinggy, zrok and others; extend with `dns_resolver_blocked_domains_site`).
The tailscale control plane is not blocked: the administrators' tailscaled needs it.
The block applies to everyone on the host; users cannot go around it, because the
egress policy lets them send DNS to this host's resolver only. Administrators and root
are not limited and may still query another resolver directly.

A blocked name is answered with `egress_policy_sinkhole` (192.0.2.53, an address no host
has), which the egress policy rejects before any exemption. The connection carries its
user's uid, so every try is counted for the person who made it
(`egress_policy_user_rejected_packets{reason="tunnel"}`, the alert EgressTunnelTried),
the administrators and root included: with NXDOMAIN a program that tried once a minute
died within a second each time and no metric ever saw it (2026-12-13). On a host without
the egress policy the answer is NXDOMAIN.

DNS over HTTPS runs on 443 and cannot be told from web traffic by port, so a program
that brings its own resolver would get past the name block. Public resolvers are closed by
name (`dns_resolver_doh_domains`, NXDOMAIN) and by address (`egress_policy_dns_addresses`,
for users). One that is in neither list still answers; the tunnel and listener metrics
below are the layer that catches what it reaches.

Without the local resolver (`egress_policy_dns_local_only: true` and a non-loopback
resolver first in `/etc/resolv.conf`) users would have no DNS, so the egress role
refuses to run then.

### New outbound connections

The new-connection limit covers every outbound TCP port but the web's and the denied
ones: SSH on any port, and every other service. It exists because a client looping on a
failing login (a script, an AI agent retrying) gets the cluster's address blocked by the
remote site long before a person notices. Connections inside the cluster are never
limited, nor an established connection's traffic. A rejected connection fails at
once with "No route to host"; `journalctl -k --grep egress-policy` shows the uid.

`/etc/ssh/ssh_config.d/40-egress-policy.conf` sets for every user (their own
`~/.ssh/config` wins, as ssh keeps the first value it reads):

- `ConnectionAttempts 1` and `ConnectTimeout 10`: one attempt, never a silent retry.
- `ControlMaster auto`, `ControlPath ~/.ssh/cm-%C`, `ControlPersist 10m`: later ssh,
  scp, rsync and git runs to the same destination reuse one connection, so they cost
  no new connection against the limit. `%C` hashes the local host name in, so homes
  shared over NFS never share a socket between nodes. These apply only where
  `~/.ssh` is writable (`Match exec`), because ssh exits when it cannot create the
  socket. `ssh -O exit HOST` closes a kept connection.

Slurm and pyxis do not use ssh, and Ansible passes its own control options on the
command line, so neither is affected.

### Inbound: roles/ingress_policy

A second table, `inet ingress_policy`, owned by `roles/ingress_policy` and switched on
by `slurm_enable_ingress_policy`, drops new inbound connections except loopback,
replies, ICMP, DHCP, the cluster's networks (`cluster_networks`),
`ingress_policy_trusted_interfaces` (a VPN interface) and `ingress_policy_tcp_ports` /
`_udp_ports` (per host: the SSH port and the web gateway's on a login node). It is its own
component, so a host can filter inbound without the egress limits and the other way
round; both tables are loaded the same way (`roles/nft_table`: their own unit,
replaced in one transaction). Turning it on turns ufw off and removes it, so one tool owns
the host's inbound filtering (on Ubuntu 24.04 ufw is itself iptables over nftables, and a packet dropped by any table is
dropped). The Docker bridge is not let in: the monitoring containers and the registry
use host networking. A port Docker publishes is held to the same rules
([Container ports](#container-ports)).

**People's sockets.** A socket a person listens on (a process in `user.slice`: their
logins and systemd user units) is reached from the host itself and the inventory's
hosts alone (`ingress_policy_people_sockets_cluster_only`, on by default), by every
address the inventory and the hosts' network facts give (each host is read in the run).
A new TCP or UDP connection to it from anywhere else is dropped and counted
(`dropped_people_sockets`) before the cluster's networks, the trusted interfaces and the
open ports are let in; only a port given its sources by name
(`ingress_policy_tcp_ports_from`, a VNC desktop) passes first. The compute nodes reach
srun's I/O and PMI ports on a login node as inventory hosts; jobs run under slurmstepd in
`system.slice`, outside the rule. A person reaches their own server through SSH port
forwarding (`ssh -L 8888:localhost:8888 <login host>`). The match is nft's `socket
cgroupv2 level 1 "user.slice"`: it needs cgroup v2 and Linux 5.13 or newer (the role
refuses a host without `/sys/fs/cgroup/user.slice`), and nft resolves the path as it
loads, so each table unit starts after the slices its rules name.

Before turning it on, the role checks every SSH session into the host: the one the run
came in on, and each established connection to a port sshd listens on, with the users
logged in from its address (systemd-logind). It refuses when the operator (the account
running Ansible) could not open a new one from where he is logged in, and warns of other
people's (a session somebody keeps open on a node the site closes to the outside must
not keep the policy from loading). It also refuses a host that opens some of
`sshd_ports` to everyone and not the others, unless those it keeps closed are listed in
`ingress_policy_cluster_ssh_ports`, the ports meant for the cluster alone (a login host
whose port 22 serves the cluster and another port the campus). On a host that is its own controller
Ansible's connection arrives over loopback, so the operator's session is the check
there; nothing proves the path through the site's own firewall.

### A segment shared with others

Where the hosts' network is reachable by machines that are not the cluster's (a
building network bridged into the cluster's switch), an address is no proof of a
host. Four settings narrow what is trusted (the MAC binding and strict ARP are on by
default, the other two off); none changes what a host of the inventory can reach:

- `cluster_trusted_sources: "{{ cluster_host_addresses }}"` (roles/network_defaults):
  the ingress table, the NFS export clients (`nfs_export_clients`), fail2ban, the log
  server (`rsyslog_allowed_senders`), a serving chrony and the NIS server trust the
  inventory's host addresses (each host's `cluster_address`, else its `ansible_host`
  inside `cluster_networks`, else the address Warewulf boots it with,
  `warewulf_node_ipaddr`; never facts) instead of the whole range. A machine that
  gives itself a free address of the range is then not let in; the next server is not
  trusted until it is in the inventory.
- `ingress_policy_mac_binding: true` with `cluster_mac` declared for every host (the MAC
  of the interface holding its cluster address; a Warewulf node whose boot interface
  holds that address declares it already, `warewulf_hwaddr`): a packet from a host's
  address with another source MAC is dropped before any accept, and an ARP message
  claiming that address for another MAC never reaches the neighbour table (a table in
  the arp family, `arp ingress_policy`). Each host binds only the hosts on its own links (inside a prefix
  of its own interfaces): a host behind a router arrives with the router's MAC and is
  trusted by its address alone. The role refuses unless every host declares a MAC and shows the
  same one now: every inventory host's network facts are read in the run
  (`roles/peer_read`), never from the fact cache. A host that cannot be read (down) does
  not stop the run: it keeps its declared binding, unchecked, and the run warns of it
  (unbinding it would let any machine take its address). An operator's session from a
  bound address with another MAC, or one the neighbour table does not know, is refused
  too.
- `ingress_policy_arp_strict: true`: `arp_ignore=1`, `arp_announce=2`,
  `send_redirects=0` (the kernel's ip-sysctl document), so a host stops answering ARP on
  one network for an address of another (a BMC leg's address on the public port).
- `ingress_policy_forward_protected_interfaces: [<bmc interface>]`: a forward chain of
  this table drops anything new forwarded into the interface from another one (trusted
  interfaces excepted), whatever Docker's tables accept: a drop in any base chain is
  final for the packet. Replies and the host's own traffic pass.

`ingress_policy_neighbour_metrics: true` reports neighbours inside `cluster_networks`
that are no inventory host's, a host's address seen at another MAC than its
`cluster_mac`, and neighbours answered across interfaces
(roles/prometheus/files/rules/ingress-policy.yml).

Before switching any of these on, render the ruleset and have the kernel check it as
root on the host (nothing is loaded): `sudo nft -c -f <file>`. One host can go first
(`-l <host>`): it trusts every inventory host by address and MAC while the others still
trust the whole range, so neither side is cut off. Switching back is the setting off and the same playbook run; at once on one host, `sudo systemctl stop
ingress-policy` removes the table (both families) until the next start or deploy.

**The way back.** A changed ingress table loads as a transaction (roles/way_back, the
one roles/netplan uses): what the kernel holds is kept (`nft list table`), with the
previous ruleset file, and the host arms a timer (`deepops-ingress-policy-way-back`) that
loads it again after `ingress_policy_way_back_seconds` (300); the run disarms it only
once it has reached the host again over a new SSH connection. On a host that is its own
controller that connection is loopback: it proves nothing of the outside path there, and
the check of the operator's session above is the guard. A table that cuts Ansible off is
therefore undone by the host itself, and the next run refuses until an operator has read
/var/backups/nft-table/ingress_policy/rolled-back and removed that directory. A first
install goes back to no table. A converged run arms nothing.

**Ports only their owner answers from.** Any user may bind an unprivileged port while
the service that owns it restarts and then answer its clients. A role declares its
ports (`include_role: nft_table, tasks_from: port_owner` with
`nft_table_port_owner: <role>` and `nft_table_port_owner_ports: [{port: 9090, uids:
[65534]}]`, tcp unless `proto: udp`); a table `inet port_owner_<role>` drops every
packet from such a port whose socket is not one of those uids (`meta skuid`, the
socket's owner), so another user's listener there answers no one. List every uid that
creates the listening socket or accepts on it.

**The distribution's nftables.service** loads /etc/nftables.conf, which begins with
`flush ruleset`, and its stop runs `nft flush ruleset`: either removes every table,
Docker's and Tailscale's too. roles/nft_table masks it
(`nft_table_distribution_service: masked`); a site that keeps its own rules there sets
`unmasked`.

**BMC networks.** `egress_policy_denied_networks` (by default every host's
`bmc_mgmt_address` network and every `bmc_ipaddr`) are refused to users on every port,
web included; the administrators reach them.

**A replaced network card.** With MAC binding on, a host whose card was replaced is
dropped by every peer until they know the new MAC: put the new MAC in its
`cluster_mac` and run `playbooks/generic/ingress-policy.yml` on every host, the
replaced one last (from its console if it cannot be reached), before it rejoins. The
alert IngressNeighbourMacChanged names the address and both MACs.

### Container ports

Ports published with `docker run -p PORT` are forwarded to the container by Docker's
DNAT, not delivered to the host, so the input chain never sees them (ufw did not
either). `ingress_policy` judges them where they are forwarded, in the same table: a new
connection whose destination was translated (`ct status dnat`) is held to the same rules as
one to the host, by the port that was asked for (`ct original proto-dst`), not the
container's own. So a published port is reached by the cluster's networks and the trusted
interfaces, and by everyone only once `ingress_policy_tcp_ports` or `_udp_ports` opens it;
`dropped_published` counts what is refused. It holds for either of Docker's firewall
backends and for podman, and for another program's port forwarding on the host. The host
itself and its containers, on a bridge that is not the host's own way out, reach such a port
as before; a node image, built where its nodes' bridges are not known, lets no container in
that way. A port served by Docker's userland proxy or by rootless Docker is a listener of
the host, and the input chain's. The first run that brings these rules, and its `--check`,
name each published port they close to strangers. That list alone, without changing
anything, a line for each host that closes one:

```bash
uv run ansible-playbook --check playbooks/generic/ingress-policy.yml 2>&1 |
  grep -o '[^ ]*: only the policy.*published ports from now on: .*'
```

A container on the same Docker network as another does not reach the other's published port
by the host's address: Docker hands that connection to its userland proxy, a listener of the
host, and the policy lets no container bridge in to the host's own ports. On a network of
their own (`docker network create NAME`, `docker run --network NAME`) it reaches the other by
its container's name and the port it serves inside. From another network of the host, and
with `--network host`, the published port is reached.

Every container a role starts uses host networking (the exporters, Prometheus, Grafana,
Alertmanager, the registry, dcgm-exporter) or publishes on an explicit address
(`-p 127.0.0.1:PORT:PORT`, or an internal one); `tests/egress-policy` fails on a publish
without an address, and `tests/service-ports` on one of a port `service_ports` does not
name. The root Docker daemon is
for administrators only (the `docker` role of the people roster requires `admin`), and
its containers' traffic is forwarded, so the per-uid limits do not apply to it.

## Audit mode: what the limits would stop

`egress_policy_mode: audit` (in `roles/network_defaults`, default `reject`, as the
resolver's block follows it too) loads the same table, except that where reject mode
rejects (a port no rule allows, DNS to another resolver, the per-user and node-wide
new-connection buckets) the packet goes through and is counted in a per-rule set keyed by user,
protocol and destination port (`audit_port`, `audit_dns`, `audit_connection_user`,
`audit_connection_node`; a protocol without ports counts as port 0), and logged as
`egress-policy audit <rule>:` with the uid. The client SSH settings apply in both
modes. An entry not seen again for `egress_policy_audit_timeout` (7 days) is dropped
and its count starts over; a set holds at most 65535 entries, past which new ones go
uncounted (still let through).

The metrics carry the counts as `egress_policy_audit_packets_total{reason, user,
proto, port}` (packets, as the reject counters: a TCP connection the far end never
answers counts its SYN retransmissions too). No alert fires on them. A week of it, in
Prometheus or Grafana's Explore:

```promql
# Who would have been stopped, how, and on which port
sort_desc(sum by (user, reason, proto, port) (increase(egress_policy_audit_packets_total[7d])))
# The same per host
sort_desc(sum by (host, user, reason, port) (increase(egress_policy_audit_packets_total[7d])))
```

The resolver follows the same mode (`dns_resolver_block_action`, from
`egress_policy_mode`): in audit unbound looks a blocked name up as usual (local-zone type
`inform`) and logs it, so nothing is blocked by name either. Every query reaches unbound
through systemd-resolved, so its log names 127.0.0.1, not a user; the names show which
tunnel services were used on the host:

```sh
journalctl -u unbound --grep ' inform ' --since -7d
```

`journalctl -k --grep 'egress-policy audit'` on a host gives the destination address
of a logged packet (at most `egress_policy_log_rate`). With the week read, either open
the port for everyone (`egress_policy_allowed_udp_ports`, or a TCP port in
`egress_policy_unlimited_tcp_ports` past the new-connection limits), exempt the account, or tell
its user; then set `egress_policy_mode: reject`.

## Alerts

`cluster_tools.egress_metrics` writes node_exporter textfile metrics every minute;
`roles/prometheus/files/rules/egress-policy.yml` alerts on them:

| Alert | When |
|---|---|
| `EgressTunnelRunning` | a tunnel program (`egress_policy_tunnel_programs`, but those in `egress_policy_tunnel_programs_allowed`) still runs as a user 5 minutes after it was found: it was not ended (`cluster_end_tunnels: report`, or the end failed) |
| `EgressTunnelEnded` | a host ended a tunnel program (`cluster_end_tunnels: enforce`, the default): the person is told what was done |
| `EgressTunnelTried` | a user's program connects to a blocked tunnel service; it names who, however short the try |
| `EgressListenerExposed` | a user's socket listens on a non-loopback address that no inbound filter keeps from outside the cluster, for 30 minutes |
| `EgressConnectionsRejected` | new outbound connections hit the per-user or node-wide limit in the last 10 minutes; its evidence names who is refused now and how many addresses each connects to |
| `EgressConnectionsUserRejected` | a person's own connections pass the per-user limit: they are told by DM while refused (`user_rule: outbound-connections`); the alert stays on the dashboards (`class: user`) |
| `EgressPolicyMetricsStale` | the metrics are over 15 minutes old |
| `EgressPolicyMetricsNeverReported` | the collector's unit is on the host and it has not written its metrics within 15 minutes |

The table itself gone missing is `HostFirewallTableMissing`, the same alert for every
table deepops loads (docs/misc/firewall.md).

Who is refused comes from the table itself: in reject mode each reason keeps a set of
the users it refused (`rejected_by_<reason>`, an element a user with its count, gone 10
minutes after their last rejection: `egress_policy_user_rejected_packets{reason,user}`),
and the new-connection buckets say how many addresses each user connects to
(`egress_policy_connection_destinations{user}`). No address is a label. Each host also publishes the per-user limit
its table is loaded with (`egress_policy_connection_user_limit{per}`, `egress_policy_connection_user_burst`, from
`egress_policy_connection_rate` and `egress_policy_connection_burst`), so the DM and the person's `usage` row state it in
figures.

All are `severity: warning`: Alertmanager posts them to the Slack channel without
the mention that critical alerts carry, so they never page; `EgressTunnelEnded` and
`EgressConnectionsUserRejected` (`class: user`) go to no channel: the administrators read
them in the notices' record, and `EgressConnectionsRejected` is their own of the latter
(`tests/monitoring-smoke` checks the routing). `EgressTunnelEnded`, `EgressTunnelTried` and
`EgressConnectionsUserRejected` also tell the person they name, by DM (the `user_rule` label;
docs/slurm-cluster/slurm-monitor.md), with what was done; the person of `EgressTunnelRunning`
sees it in `usage` alone. Tunnel programs are forbidden, and
`cluster_tools.egress_metrics` ends each it finds within the minute (`cluster_end_tunnels`;
nobody is exempt), SIGTERM first and SIGKILL 10 seconds later.
`EgressListenerExposed` is the administrators' alone: the ingress policy keeps every
socket a person opens to the cluster's hosts, so it fires only where that policy is
missing or turned off, or for a user's process outside `user.slice` on an open port. A program in `egress_policy_tunnel_programs_allowed`
is in the metrics with `allowed="true"`, and nobody is told of it.

## Turning it on

1. Set the site's resolvers, the cluster's networks (`cluster_networks`, every network
   jobs talk over: the management network, an IPoIB or storage network) in
   `config/group_vars/all.yml`, and give the people.yml role `deployer` to whoever the
   limits leave out (`egress_policy_exempt_uids`):

   ```yaml
   dns_resolver_upstreams: [192.0.2.53, 198.51.100.53]
   cluster_networks: [10.0.0.0/16]
   ```

2. Preview on one host, apply there, test, then the rest; the resolver first:

   ```sh
   ansible-playbook -K --check --diff -l <host> playbooks/generic/dns-resolver.yml
   ansible-playbook -K -l <host> playbooks/generic/dns-resolver.yml
   ansible-playbook -K --check --diff -l <host> playbooks/generic/egress-policy.yml
   ansible-playbook -K -l <host> playbooks/generic/egress-policy.yml
   sudo nft list table inet egress_policy
   ```

3. Set `slurm_enable_dns_resolver: true` and `slurm_enable_egress_policy: true` so the
   cluster deploy keeps them.

To see first whom the limits would stop, deploy with `egress_policy_mode: audit`,
read a week (above), then switch to `reject`.

`sudo systemctl stop egress-policy` removes the table at once (until the next start or
deploy). Turning `slurm_enable_egress_policy` off removes everything the role installed
at the next deploy; `-e egress_policy_state=absent` does so at once on the hosts run on.

## Variables

<!-- BEGIN GENERATED: role-variables:egress_policy -->
| Variable | Default | Description |
|---|---|---|
| `egress_policy_state` | `present` | present applies the policy; absent removes the table, its unit, the SSH drop-in and the metrics (the way back); kept does nothing. A deploy sets it from slurm_enable_egress_policy (docs/deepops/component-state.md). |
| `egress_policy_audit_timeout` | `7d` | How long audit mode (egress_policy_mode, roles/network_defaults) keeps a user, protocol and port it has not seen again (nft timeout units); its count starts over. |
| `egress_policy_restricted_uids` | `['{{ people_uid_min }}-{{ people_uid_max }}', 65536-4294967294]` | Who is a user: the uids whose outside traffic is limited ("A-B" or "N"): a person's account (people_uid_min to people_uid_max, roles/people_defaults, but deepops' service accounts in it, system_account_uids; below are root and the system's accounts, above systemd's DynamicUser range and nobody, which containerized services run as), and the subordinate uids above 65535, which a rootless container's processes run as. |
| `egress_policy_exempt_uids` | `'{{ people \| people_holders(''deployer'') \| people_here(egress_policy_accounts.ansible_facts.getent_passwd) \| people_uids(''deployer'') }}'` | Users exempt from the limits, by uid: the deployers (people.yml role deployer, the top of the roster's ladder, roles/people_defaults), each by the UID this host gives them (people_here). Tunnel programs stay forbidden to them. |
| `egress_policy_denied_networks` | `'{{ hostvars \| bmc_networks(groups \| machines) }}'` | Destinations users may never reach, on any port, the cluster's networks included: the BMC networks the inventory names (each host's bmc_mgmt_address network and every bmc_ipaddr, plugins/filter/bmc.py bmc_networks), whose web and Redfish interfaces are guarded by the BMC's login alone. The deployers (egress_policy_exempt_uids) still reach them. |
| `egress_policy_unlimited_tcp_ports` | `[80, 443]` | Outside the cluster users open TCP connections to any port: to these with no limit (web), |
| `egress_policy_denied_tcp_ports` | `[25]` | to these never (mail submission straight to other servers: spam from a compromised account gets the cluster's address listed), |
| `egress_policy_allowed_udp_ports` | `[123, 3478, 41641]` | and to every other port through the new-connection limits below. UDP only to these ports: NTP, and the mesh VPN allowed below (Tailscale's STUN, 3478, and its WireGuard port, 41641, which it otherwise relays over TCP 443 more slowly); QUIC on UDP 443 is not allowed. |
| `egress_policy_dns_local_only` | `true` | Users send DNS (53, and DNS over TLS on 853) only to this host's own resolver (roles/dns_resolver, which blocks tunnel services by name), never to another resolver, internal ones included, so the block cannot be bypassed. The role refuses to run while /etc/resolv.conf does not name a loopback resolver first. false lets users query any resolver. |
| `egress_policy_dns_addresses` | `[8.8.8.8, 8.8.4.4, 1.1.1.1, 1.0.0.1, 1.1.1.2, 1.0.0.2, 1.1.1.3, 1.0.0.3, 104.16.248.249, 104.16.249.249, 9.9.9.9, 149.112.112.112, 208.67.222.222, 208.67.220.220, 94.140.14.14, 94.140.15.15, '2001:4860:4860::8888', '2001:4860:4860::8844', '2606:4700:4700::1111', '2606:4700:4700::1001', '2620:fe::fe', '2620:fe::9']` | Public resolvers that answer DNS over HTTPS, closed to users on every port with the above (their names: dns_resolver_doh_domains): a program with its own resolver would get past the resolver's block. |
| `egress_policy_allow_ping` | `true` | Users may ping hosts outside the cluster (ICMP echo). |
| `egress_policy_connection_rate` | `20/minute` | New outbound TCP connections outside the cluster on a port of neither list above (SSH and every other but web), limited per user and destination address by a token bucket (burst, then rate), and for the whole node: a client looping on a failing login gets the cluster's address blocked by the remote site long before a person notices. New connections only; a rejected one fails at once. |
| `egress_policy_connection_burst` | `30` |  |
| `egress_policy_connection_node_rate` | `'{{ ''600/minute'' if inventory_hostname in groups[''slurm-login''] \| default([]) else ''60/minute'' }}'` | The node-wide bucket is generous on login nodes, where many people work at once. |
| `egress_policy_connection_node_burst` | `'{{ 1200 if inventory_hostname in groups[''slurm-login''] \| default([]) else 120 }}'` |  |
| `egress_policy_log_rate` | `10/minute` | Log rejected connections to the kernel log, with the uid (journalctl -k), at most this often, and at this level (nft's names: emerg, alert, crit, err, warn, notice, info, debug). A refusal is the policy at work, not a fault of the kernel's: left to nft's own default (warn) each one counted among the host's warnings. |
| `egress_policy_log_level` | `info` |  |
| `egress_policy_ssh_client_options` | `{ConnectTimeout: 10, ConnectionAttempts: 1}` | Client SSH settings for every user (/etc/ssh/ssh_config.d; a user's ~/.ssh/config wins). One attempt with a timeout, so a script cannot retry in a tight loop. |
| `egress_policy_ssh_multiplex_options` | `{ControlMaster: auto, ControlPath: ~/.ssh/cm-%C, ControlPersist: 10m}` | One connection per destination, reused by every later ssh, scp and rsync to it (`ssh -O exit HOST` ends it). Only where ~/.ssh is writable: ssh exits when it cannot make the socket. {} turns it off. |
| `egress_policy_ssh_client_file` | `/etc/ssh/ssh_config.d/40-egress-policy.conf` |  |
| `egress_policy_metrics` | `true` | Listening sockets of users and running tunnel programs, as node_exporter textfile metrics (roles/prometheus/files/rules/egress-policy.yml alerts on them). |
| `egress_policy_metrics_interval` | `60s` |  |
| `egress_policy_tunnel_programs` | `[cloudflared, ngrok, frpc, frps, bore, lt, localtunnel, chisel, zrok, rathole, gost, inlets, pagekite.py, tunnelto, tmole, loophole, playit, wstunnel, devtunnel, code tunnel, code-tunnel, tailscaled, tailscale funnel, tailscale routes, zerotier-one, wireguard-go]` | Tunnel programs, by executable or script name (a release's file name too: frpc_linux_amd64_v0.3), or "program subcommand". `ssh -R` to a host outside the cluster publishes a port of it there and is reported beside them. |
| `egress_policy_tunnel_programs_allowed` | `[tailscaled]` | Of those, what the site lets users run (in the metrics, allowed="true", without an alert): a mesh VPN whose access each user's own account controls (tailscaled, for one), never a service that publishes a port to the internet (tailscale funnel) nor one that opens the cluster's networks (tailscale routes: both blocked by default). |
<!-- END GENERATED: role-variables:egress_policy -->

<!-- BEGIN GENERATED: role-variables:ingress_policy -->
| Variable | Default | Description |
|---|---|---|
| `ingress_policy_state` | `present` | present applies the filter; absent removes the table and its unit (everything is let in again; ufw stays removed); kept does nothing. A deploy sets it from slurm_enable_ingress_policy (docs/deepops/component-state.md). |
| `ingress_policy_tcp_ports` | `[]` | Ports open to everyone: a number or "A-B". The SSH port and the web gateway's on a login host; set them per host or group. |
| `ingress_policy_tcp_ports_from` | `{}` | Ports open to the named sources alone: a port (or "A-B") -> its addresses or networks (one person's desktop from their own address). sshd's ports are not given here. ingress_policy_tcp_ports_from: {5901: [192.0.2.7]} |
| `ingress_policy_cluster_ssh_ports` | `[]` | Ports of sshd_ports meant for the cluster alone, not opened to everyone: reached from the cluster's networks and the trusted interfaces only, while users from outside come in on the others (a login host whose port 22 serves the cluster and another port the campus). A host that opens some of sshd_ports and not the others is refused unless the ones it keeps closed are listed here. |
| `ingress_policy_ssh_new_per_minute` | `600` | New SSH connections from one address outside the cluster's networks, per minute, past which they are dropped (0: no limit): a ceiling against a flood only, far above what a whole lab behind one address opens. Each person's own limit is roles/ssh_rate's. |
| `ingress_policy_ssh_new_burst` | `200` |  |
| `ingress_policy_udp_ports` | `[]` |  |
| `ingress_policy_trusted_interfaces` | `[]` | Interfaces whose traffic is let in like the cluster's networks (a VPN such as tailscale0). |
| `ingress_policy_internal_sources` | `'{{ cluster_trusted_sources }}'` | The sources let in on every port: the cluster's trusted sources (roles/network_defaults cluster_trusted_sources: cluster_networks, or only the inventory's host addresses). |
| `ingress_policy_people_sockets_cluster_only` | `true` | A socket a person listens on (a process in user.slice: their logins and systemd user units) is reached from this host and the inventory's hosts alone, by every address the inventory and their facts give (the compute nodes connect back to srun's ports); a new connection from anywhere else is dropped, whatever source, interface or open port the rules after it let in. Only a port given its sources by name (ingress_policy_tcp_ports_from) passes before it. Jobs run in system.slice. |
| `ingress_policy_arp_strict` | `true` | Answer ARP only for an address of the interface asked on, announce from the address of the target's interface, and send no ICMP redirects (net.ipv4.conf arp_ignore=1, arp_announce=2, send_redirects=0, the kernel's ip-sysctl document): a host stops answering on one network for the addresses of another (a management leg's address on the public port) and never offers itself as a router. No host on its own network is affected: each asks for an address on the interface that holds it. |
| `ingress_policy_forward_protected_interfaces` | `[]` | Interfaces into which nothing may be forwarded from another interface, unless it is a reply or comes from a trusted interface (a management or BMC network on a host that forwards, as Docker makes every host do): a forward chain of this table drops it whatever any other table accepts. A host's own traffic to them (the output path) and containers' traffic elsewhere are untouched. |
| `ingress_policy_neighbour_metrics` | `false` | Neighbour metrics (node_exporter textfile, cluster_tools.neighbour_metrics): neighbours inside cluster_networks that are not the inventory's hosts, a host's address seen with another MAC than its declared one, and neighbours learned on an interface other than the one holding their network (the host answering ARP across interfaces). |
| `ingress_policy_neighbour_metrics_interval` | `60s` |  |
| `ingress_policy_neighbour_recent_seconds` | `900` | A neighbour counts as answered across interfaces while its entry is younger than this. |
| `ingress_policy_lockout_check` | `true` | Judge every SSH session into the host before the filter loads: refuse when the one Ansible came in on, or one of the operator's (the account running Ansible), could not be opened again (not from the trusted sources with the declared MAC, not over a trusted interface, not to an open port); warn of other people's. |
| `ingress_policy_way_back_seconds` | `300` | A changed table loads with a way back (roles/way_back through roles/nft_table): the host puts the previous table back after this many seconds unless the run reaches it again over a new connection first; a converged run arms nothing. 0 loads without one. |
<!-- END GENERATED: role-variables:ingress_policy -->

<!-- BEGIN GENERATED: role-variables:dns_resolver -->
| Variable | Default | Description |
|---|---|---|
| `dns_resolver_state` | `present` | present runs the resolver; absent puts the OS's own setup back; kept does nothing. A deploy sets it from deepops_components (slurm_enable_dns_resolver). |
| `dns_resolver_dnssec` | `true` | Validate DNSSEC (unbound's default on Ubuntu). Turn off only when the upstreams strip DNSSEC records, which makes every signed name fail. |
| `dns_resolver_blocked_domains` | `[ngrok.io, ngrok.com, ngrok.app, ngrok.dev, ngrok-free.app, ngrok-free.dev, ngrok-agent.com, trycloudflare.com, cfargotunnel.com, argotunnel.com, devtunnels.ms, tunnels.api.visualstudio.com, loca.lt, localtunnel.me, localhost.run, lhr.life, serveo.net, serveousercontent.com, bore.pub, pinggy.io, pinggy.link, pinggy.online, zrok.io, playit.gg, localxpose.io, loclx.io, tunnelmole.com, tunnelmole.net, telebit.cloud]` | Names blocked, with every name below them (dns_resolver_block_action): tunnel and expose services (an agent's control connection and the public URLs it hands out). The tailscale control plane is not here: the administrators' tailscaled needs it, and users cannot run a tunnel through it without a tailscaled of their own, which the metrics report. |
| `dns_resolver_blocked_domains_site` | `[]` | More names the site blocks, added to the list above. |
| `dns_resolver_doh_domains` | `[use-application-dns.net, dns.google, dns.google.com, cloudflare-dns.com, one.one.one.one, dns.quad9.net, doh.opendns.com, dns.adguard-dns.com, doh.cleanbrowsing.org, dns.nextdns.io, doh.mullvad.net]` | DNS over HTTPS, answered NXDOMAIN: a program that brings its own resolver would get past the list above. Clients go back to the host's resolver; use-application-dns.net is the name Firefox asks to learn that a network wants that (https://support.mozilla.org/kb/canary-domain-use-application-dnsnet). Their addresses: egress_policy_dns_addresses. |
| `dns_resolver_block_action` | `"{{ 'inform' if egress_policy_mode == 'audit'\n   else 'redirect' if (deepops_components \| default({})).get('egress_policy') == 'present' else 'always_nxdomain' }}"` | What unbound does with a blocked name (unbound.conf(5), local-zone types): redirect answers egress_policy_sinkhole, where the egress policy rejects and counts who connects; always_nxdomain answers NXDOMAIN; inform resolves it as usual and logs the name (journalctl -u unbound). It follows egress_policy_mode (roles/network_defaults), so audit blocks nothing here either: inform while it is audit, else redirect where the egress policy runs and always_nxdomain where it does not. |
<!-- END GENERATED: role-variables:dns_resolver -->
